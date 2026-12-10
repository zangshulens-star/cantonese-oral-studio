"""End-to-end FastAPI REST API integration tests for Cantonese Oral Studio."""

from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from backend.app import MAX_MULTIPART_REQUEST_BYTES, create_app
from backend.config import Settings, get_ffmpeg_exe
from backend.models import SpeedTier, VoiceId
from backend.storage import InvalidPathError, WorkspaceStorage
from backend.tts_engine import TTSClipResult, probe_audio_duration_ms
from backend.vision_bridge import (
    QueueOperation,
    VisionBridge,
    VisionChatResult,
    VisionSubmittedTurn,
    VisionTurnPollResult,
)


def _make_fixture_mp3(path: Path, duration_ms: int = 450) -> Path:
    if path.exists():
        return path
    proc = subprocess.run(
        [
            get_ffmpeg_exe(),
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=520:sample_rate=24000",
            "-t",
            f"{duration_ms / 1000.0:.3f}",
            "-c:a",
            "libmp3lame",
            "-ar",
            "24000",
            "-ac",
            "1",
            "-b:a",
            "48k",
            "-y",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return path


class _FakeTTS:
    def __init__(self, fixture_mp3: Path) -> None:
        self.fixture_mp3 = fixture_mp3
        self.duration_ms = probe_audio_duration_ms(fixture_mp3)

    async def synthesize(
        self,
        tts_text: str,
        voice: VoiceId | str = VoiceId.hiu_maan,
        rate: SpeedTier | str = SpeedTier.slow,
    ) -> TTSClipResult:
        return TTSClipResult(
            audio_path=self.fixture_mp3,
            duration_ms=self.duration_ms,
            boundaries=[{"text": tts_text, "offset": 0, "duration": self.duration_ms * 10_000}],
            cache_hit=True,
            tts_text=tts_text,
            voice=str(voice),
            rate=str(rate),
        )


def test_offline_mode_health_samples_queue_generation_and_downloads(tmp_path: Path) -> None:
    mp3_fixture = _make_fixture_mp3(tmp_path / "voice.mp3")
    opened_paths: list[Path] = []
    cfg = Settings.from_env({"DATA_DIR": str(tmp_path / "data")})
    app = create_app(
        settings=cfg,
        tts_provider=_FakeTTS(mp3_fixture),
        folder_opener=lambda p: opened_paths.append(p),
    )

    with TestClient(app) as client:
        # 1. Health reports offline provider cleanly with extraction_prompt
        health = client.get("/api/health")
        assert health.status_code == 200
        hdata = health.json()
        assert hdata["status"] == "ok"
        assert hdata["ffmpeg_available"] is True
        assert hdata["vision"]["provider"] == "offline"
        assert hdata["vision"]["reachable"] is False
        assert "cantonese-queue-ops" in hdata["extraction_prompt"]

        # 2. Load 8 original starter sample sentences
        sample_resp = client.post("/api/queue/load-sample", json={"mode": "replace"})
        assert sample_resp.status_code == 200
        queue = sample_resp.json()["queue"]
        assert len(queue) == 8
        assert queue[0]["display_text"] == "早晨！今日天氣好好，不如去飲茶吖？"
        assert queue[1]["display_text"] == "你今日开会要唔要 OT 呀？"
        assert queue[4]["tts_text"] == "咁，我哋聽日再傾啦！"

        # 3. Split slashes expands dual sentences
        split_resp = client.post("/api/queue/split-slashes", json={})
        assert split_resp.status_code == 200
        assert split_resp.json()["expanded_count"] == 2
        assert len(split_resp.json()["queue"]) == 10

        # 4. Script conversion & single-line audition
        conv_resp = client.post("/api/queue/convert", json={"script": "simplified"})
        assert conv_resp.status_code == 200
        assert "冻柠茶" in conv_resp.json()["queue"][4]["display_text"]

        aud_resp = client.post(
            "/api/tts/audition",
            json={"display_text": "早晨！", "speed": "slow"},
        )
        assert aud_resp.status_code == 200
        assert aud_resp.json()["media_type"] == "audio/mpeg"
        assert len(aud_resp.json()["chars"]) == 3

        # 5. Trim to 2 items and generate MP3 + offline HTML + WeChat MP4
        two_items = conv_resp.json()["queue"][:2]
        assert client.put("/api/queue", json={"queue": two_items}).status_code == 200
        gen_resp = client.post("/api/generate", json={"title": "第 1 课 跟读"})
        assert gen_resp.status_code == 200
        job = gen_resp.json()
        job_id = job["job_id"]
        assert "merged.mp3" in job["files"]
        assert "karaoke.html" in job["files"]

        mp4_resp = client.post(f"/api/jobs/{job_id}/export-mp4")
        assert mp4_resp.status_code == 200
        mp4_meta = mp4_resp.json()["files"]["wechat_karaoke.mp4"]
        clean_url = mp4_meta["clean_download_url"]

        # 6. Clean query-free download supports HEAD & GET with nosniff
        head_resp = client.head(clean_url)
        assert head_resp.status_code == 200
        assert head_resp.headers["x-content-type-options"] == "nosniff"
        assert "attachment;" in head_resp.headers["content-disposition"]

        get_resp = client.get(clean_url)
        assert get_resp.status_code == 200
        assert len(get_resp.content) == mp4_meta["size_bytes"]

        # Reject path traversal and non-allowlisted filenames on download & open-folder
        assert client.get(f"/api/download/{job_id}/job.json").status_code == 400
        assert client.get(f"/api/download/{job_id}/..%2Fjob.json").status_code == 400
        assert client.post(
            f"/api/jobs/{job_id}/open-folder", json={"filename": "job.json"}
        ).status_code == 400

        # Valid open-folder invokes injected folder opener
        open_resp = client.post(
            f"/api/jobs/{job_id}/open-folder", json={"filename": "wechat_karaoke.mp4"}
        )
        assert open_resp.status_code == 200
        assert len(opened_paths) == 1
        assert opened_paths[0].name == "wechat_karaoke.mp4"

        # 7. Offline paste import works without API keys
        imp_resp = client.post(
            "/api/queue/import",
            json={
                "raw_text": "早晨！ | 早上好！\n唔使唔該，慢慢行！ | 不用客气！",
                "mode": "replace",
                "split_slashes": True,
            },
        )
        assert imp_resp.status_code == 200
        assert imp_resp.json()["added_count"] == 2


def test_async_chat_submit_poll_recover_and_undo_with_openai_mock(tmp_path: Path) -> None:
    mp3_fixture = _make_fixture_mp3(tmp_path / "voice.mp3")

    async def mock_handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.02)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": (
                                "已为你整理 2 句日常粤语：\n```cantonese-queue-ops\n"
                                '{"action":"replace_queue","items":['
                                '{"display_text":"早晨！","note":"早上好！"},'
                                '{"display_text":"請問去地鐵站要行幾耐呀？","note":"请问去地铁站要走多久呀？"}'
                                "]}\n```"
                            ),
                        }
                    }
                ]
            },
        )

    cfg = Settings.from_env(
        {
            "DATA_DIR": str(tmp_path / "data"),
            "LLM_PROVIDER": "openai_compatible",
            "LLM_BASE_URL": "https://mock.api.local/v1",
            "LLM_API_KEY": "mock-key-abc",
            "LLM_MODEL": "gpt-4o-mini",
        }
    )
    bridge = VisionBridge(settings=cfg, transport=httpx.MockTransport(mock_handler))
    app = create_app(settings=cfg, tts_provider=_FakeTTS(mp3_fixture), vision_bridge=bridge)

    with TestClient(app) as client:
        submit = client.post(
            "/api/chat/submit",
            data={"message": "提取两句例句", "fresh_session": "false"},
        )
        assert submit.status_code == 200
        sub_data = submit.json()
        prompt_id = sub_data["prompt_id"]
        session_id = sub_data["session_id"]

        # Poll until completed
        status_data: dict[str, Any] = {}
        for _ in range(40):
            resp = client.get(f"/api/chat/status/{prompt_id}", params={"session_id": session_id})
            assert resp.status_code == 200
            status_data = resp.json()
            if status_data["status"] == "completed":
                break
        assert status_data["status"] == "completed"
        assert len(status_data["queue"]) == 2

        # Recover reports already_applied cleanly
        rec = client.post("/api/chat/recover")
        assert rec.status_code == 200
        assert rec.json()["already_applied"] is True

        # Undo restores previous empty queue
        undo = client.post("/api/chat/undo")
        assert undo.status_code == 200
        assert undo.json()["queue"] == []

        # Reset session clears chat history
        reset = client.post("/api/session/reset")
        assert reset.status_code == 200
        assert reset.json()["ok"] is True
        assert client.get("/api/workspace").json()["chat_history"] == []


def _make_valid_image_bytes(fmt: str = "PNG", size: tuple[int, int] = (32, 32)) -> bytes:
    img = Image.new("RGB", size, (40, 120, 200))
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def test_cors_allowlist_and_cross_origin_mutation_rejection(tmp_path: Path) -> None:
    mp3_fixture = _make_fixture_mp3(tmp_path / "voice.mp3")

    # 1. Default config has empty cors_allow_origins: cross-origin mutations rejected with 403
    cfg_default = Settings.from_env({"DATA_DIR": str(tmp_path / "data_default")})
    assert cfg_default.cors_allow_origins == ()
    app_default = create_app(settings=cfg_default, tts_provider=_FakeTTS(mp3_fixture))

    with TestClient(app_default) as client:
        # Disallowed cross-origin GET does not get Access-Control-Allow-Origin
        get_resp = client.get("/api/health", headers={"Origin": "https://evil.example"})
        assert get_resp.status_code == 200
        assert "access-control-allow-origin" not in get_resp.headers
        assert get_resp.headers.get("access-control-allow-credentials") != "true"

        # Disallowed cross-origin POST / PUT / DELETE rejected with 403
        bad_post = client.post(
            "/api/queue/load-sample",
            json={"mode": "replace"},
            headers={"Origin": "https://evil.example"},
        )
        assert bad_post.status_code == 403

        bad_null = client.put(
            "/api/queue",
            json={"queue": []},
            headers={"Origin": "null"},
        )
        assert bad_null.status_code == 403

        # Same-origin POST (matching exact scheme + Host header) succeeds
        same_origin_post = client.post(
            "/api/queue/load-sample",
            json={"mode": "replace"},
            headers={"Origin": "http://testserver"},
        )
        assert same_origin_post.status_code == 200

        # Same-origin with explicit default port :80 for http normalizes to http://testserver
        same_origin_default_port = client.put(
            "/api/queue",
            json={"queue": []},
            headers={"Origin": "http://testserver:80"},
        )
        assert same_origin_default_port.status_code == 200

        # Wrong scheme (https://testserver against http://testserver) MUST be rejected with 403
        wrong_scheme_post = client.post(
            "/api/queue/load-sample",
            json={"mode": "replace"},
            headers={"Origin": "https://testserver"},
        )
        assert wrong_scheme_post.status_code == 403

        wrong_scheme_put = client.put(
            "/api/queue",
            json={"queue": []},
            headers={"Origin": "https://testserver"},
        )
        assert wrong_scheme_put.status_code == 403

        # Wrong port on same host MUST be rejected with 403
        wrong_port_post = client.post(
            "/api/queue/load-sample",
            json={"mode": "replace"},
            headers={"Origin": "http://testserver:8080"},
        )
        assert wrong_port_post.status_code == 403

    # 2. Explicit CORS_ALLOW_ORIGINS permits only allowlisted origins with allow_credentials=False
    cfg_allow = Settings.from_env(
        {
            "DATA_DIR": str(tmp_path / "data_allow"),
            "CORS_ALLOW_ORIGINS": "http://127.0.0.1:5173,http://localhost:5173",
        }
    )
    app_allow = create_app(settings=cfg_allow, tts_provider=_FakeTTS(mp3_fixture))
    with TestClient(app_allow) as client:
        allowed_post = client.post(
            "/api/queue/load-sample",
            json={"mode": "replace"},
            headers={"Origin": "http://127.0.0.1:5173"},
        )
        assert allowed_post.status_code == 200
        assert allowed_post.headers.get("access-control-allow-origin") == "http://127.0.0.1:5173"
        assert allowed_post.headers.get("access-control-allow-credentials") != "true"

        denied_post = client.post(
            "/api/queue/load-sample",
            json={"mode": "replace"},
            headers={"Origin": "http://127.0.0.1:9999"},
        )
        assert denied_post.status_code == 403


def test_upload_byte_verification_caps_and_nosniff(tmp_path: Path) -> None:
    mp3_fixture = _make_fixture_mp3(tmp_path / "voice.mp3")

    async def ok_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": '收到！\n```cantonese-queue-ops\n{"action":"reply_only","items":[]}\n```',
                        }
                    }
                ]
            },
        )

    cfg = Settings.from_env(
        {
            "DATA_DIR": str(tmp_path / "data"),
            "LLM_PROVIDER": "openai_compatible",
            "LLM_BASE_URL": "https://mock.api.local/v1",
            "LLM_API_KEY": "SYNTHETIC_TEST_upload_key_123",
        }
    )
    bridge = VisionBridge(settings=cfg, transport=httpx.MockTransport(ok_handler))
    app = create_app(settings=cfg, tts_provider=_FakeTTS(mp3_fixture), vision_bridge=bridge)

    png_bytes = _make_valid_image_bytes("PNG")

    with TestClient(app) as client:
        # 1. Spoofed plain text masquerading as .jpg is rejected 400
        spoofed = client.post(
            "/api/chat/submit",
            data={"message": "check"},
            files=[("images", ("fake.jpg", b"<html>not a jpeg</html>", "image/jpeg"))],
        )
        assert spoofed.status_code == 400

        # 2. Valid PNG bytes with mismatched .jpg extension / image/jpeg MIME rejected 400
        mismatch = client.post(
            "/api/chat/submit",
            data={"message": "check"},
            files=[("images", ("actually_png.jpg", png_bytes, "image/jpeg"))],
        )
        assert mismatch.status_code == 400

        # 3. Valid PNG bytes with .png extension but mismatched Content-Type rejected 400
        ct_mismatch = client.post(
            "/api/chat/submit",
            data={"message": "check"},
            files=[("images", ("real.png", png_bytes, "image/jpeg"))],
        )
        assert ct_mismatch.status_code == 400

        # 4. More than MAX_CHAT_IMAGES (10) rejected 400
        eleven_files = [
            ("images", (f"img_{i}.png", png_bytes, "image/png")) for i in range(11)
        ]
        too_many = client.post(
            "/api/chat/submit",
            data={"message": "many"},
            files=eleven_files,
        )
        assert too_many.status_code == 400

        # 5. Aggregate upload cap (> 30 MB across 3 x 11 MB payloads) rejected 413
        # Build a valid PNG padded with trailing bytes (or 3 x 11 MB valid PNGs? Pillow accepts PNG + trailing data,
        # OR even faster: test with 3 payloads of 11 MB where aggregate check triggers before PIL verify on 3rd!)
        big_chunk = png_bytes + (b"\x00" * (11 * 1024 * 1024 - len(png_bytes)))
        too_large_total = client.post(
            "/api/chat/submit",
            data={"message": "heavy"},
            files=[
                ("images", ("a.png", big_chunk, "image/png")),
                ("images", ("b.png", big_chunk, "image/png")),
                ("images", ("c.png", big_chunk, "image/png")),
            ],
        )
        assert too_large_total.status_code == 413

        # 6. Valid PNG upload succeeds and GET /api/uploads/{filename} includes X-Content-Type-Options: nosniff
        ok_resp = client.post(
            "/api/chat/submit",
            data={"message": "valid image"},
            files=[("images", ("good.png", png_bytes, "image/png"))],
        )
        assert ok_resp.status_code == 200
        uploaded_url = ok_resp.json()["images"][0]["url"]
        serve_resp = client.get(uploaded_url)
        assert serve_resp.status_code == 200
        assert serve_resp.headers.get("x-content-type-options") == "nosniff"
        assert serve_resp.content == png_bytes


def _create_dir_link(link_path: Path, target_dir: Path) -> bool:
    """Create a directory junction on Windows (no admin needed) or symlink on POSIX."""
    if sys.platform == "win32":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.returncode == 0
    try:
        os.symlink(target_dir, link_path, target_is_directory=True)
        return True
    except OSError:
        return False


def test_storage_junction_and_spa_index_containment(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    secret_png = outside / "leaked.png"
    secret_png.write_bytes(_make_valid_image_bytes("PNG"))

    # 1. Junction/symlink at uploads_dir is rejected BEFORE resolve() containment
    data_root = tmp_path / "data_with_junction"
    data_root.mkdir()
    uploads_link = data_root / "uploads"
    assert _create_dir_link(uploads_link, outside), "Failed to create directory junction/symlink"

    storage = WorkspaceStorage(Settings.from_env({"DATA_DIR": str(data_root)}))
    with pytest.raises(InvalidPathError):
        storage.resolve_upload_path("leaked.png")

    # 2. Junction/symlink at data_dir itself is rejected
    data_link = tmp_path / "data_link"
    assert _create_dir_link(data_link, outside)
    linked_storage = WorkspaceStorage(Settings.from_env({"DATA_DIR": str(data_link)}))
    with pytest.raises(InvalidPathError):
        linked_storage.load_workspace()

    # 3. SPA dist/index.html symlink or dist/ junction is rejected with 404
    fake_root = tmp_path / "spa_project"
    frontend_dir = fake_root / "frontend"
    frontend_dir.mkdir(parents=True)
    outside_dist = tmp_path / "outside_dist"
    outside_dist.mkdir()
    (outside_dist / "index.html").write_text("<html>outside</html>", encoding="utf-8")

    dist_link = frontend_dir / "dist"
    assert _create_dir_link(dist_link, outside_dist)

    cfg = Settings(project_root=fake_root, data_dir=tmp_path / "spa_data")
    mp3_fixture = _make_fixture_mp3(tmp_path / "voice.mp3")
    app = create_app(settings=cfg, tts_provider=_FakeTTS(mp3_fixture))
    with TestClient(app) as client:
        assert client.get("/").status_code == 404
        assert client.get("/index.html").status_code == 404


@pytest.mark.asyncio
async def test_concurrent_session_reset_discards_stale_status_and_recovery(tmp_path: Path) -> None:
    mp3_fixture = _make_fixture_mp3(tmp_path / "voice.mp3")
    poll_entered = asyncio.Event()
    allow_poll_finish = asyncio.Event()
    recover_entered = asyncio.Event()
    allow_recover_finish = asyncio.Event()

    stale_result = VisionChatResult(
        session_id="sess_old",
        prompt_id="prompt_old",
        reply_text="过期结果",
        clean_reply_text="过期结果",
        operation=QueueOperation(
            action="replace_queue",
            items=[{"display_text": "唔應該寫入！", "note": "stale"}],
        ),
    )

    class _RaceBridge:
        provider = "openai_compatible"
        base_url = "https://mock.api.local"
        model = "gpt-4o-mini"

        async def probe(self) -> dict[str, Any]:
            return {
                "provider": "openai_compatible",
                "status": "configured",
                "configured": True,
                "reachable": False,
                "base_url": self.base_url,
                "model": self.model,
                "error": None,
            }

        def get_session_summary(self) -> dict[str, Any]:
            return {
                "provider": self.provider,
                "bound": True,
                "session_id": "sess_old",
                "base_url": self.base_url,
                "model": self.model,
                "created_at": "2026-01-01T00:00:00Z",
            }

        async def poll_chat_turn(self, session_id: str, prompt_id: str) -> VisionTurnPollResult:
            poll_entered.set()
            await allow_poll_finish.wait()
            return VisionTurnPollResult(
                state="completed",
                session_id=session_id,
                prompt_id=prompt_id,
                result=stale_result,
            )

        async def collect_latest_completed_turn(
            self, session_id: str | None = None
        ) -> VisionTurnPollResult | None:
            recover_entered.set()
            await allow_recover_finish.wait()
            return VisionTurnPollResult(
                state="completed",
                session_id="sess_old",
                prompt_id="prompt_old_rec",
                result=stale_result.model_copy(update={"prompt_id": "prompt_old_rec"}),
            )

        async def reset_session(self) -> dict[str, Any]:
            return self.get_session_summary()

    cfg = Settings.from_env({"DATA_DIR": str(tmp_path / "race_data")})
    app = create_app(
        settings=cfg,
        tts_provider=_FakeTTS(mp3_fixture),
        vision_bridge=_RaceBridge(),
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 1. Race GET /api/chat/status/{prompt_id} against POST /api/session/reset
        status_task = asyncio.create_task(
            client.get("/api/chat/status/prompt_old", params={"session_id": "sess_old"})
        )
        await asyncio.wait_for(poll_entered.wait(), timeout=2.0)

        reset_resp = await client.post("/api/session/reset")
        assert reset_resp.status_code == 200

        allow_poll_finish.set()
        status_resp = await status_task
        assert status_resp.status_code == 200
        assert status_resp.json()["status"] == "not_found"

        ws_after_status = (await client.get("/api/workspace")).json()
        assert ws_after_status["queue"] == []
        assert ws_after_status["chat_history"] == []

        # 2. Race POST /api/chat/recover against POST /api/session/reset
        recover_task = asyncio.create_task(client.post("/api/chat/recover"))
        await asyncio.wait_for(recover_entered.wait(), timeout=2.0)

        reset_resp2 = await client.post("/api/session/reset")
        assert reset_resp2.status_code == 200

        allow_recover_finish.set()
        recover_resp = await recover_task
        assert recover_resp.status_code == 200
        assert recover_resp.json()["recovered"] is False

        ws_after_recover = (await client.get("/api/workspace")).json()
        assert ws_after_recover["queue"] == []
        assert ws_after_recover["chat_history"] == []


@pytest.mark.asyncio
async def test_multipart_prespool_size_cap_max_files_and_truncated_jpeg(tmp_path: Path) -> None:
    """Regression: pre-spool Content-Length & chunked stream 413, max_files 400, and truncated JPEG 400."""
    mp3_fixture = _make_fixture_mp3(tmp_path / "voice.mp3")

    async def ok_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": '收到！\n```cantonese-queue-ops\n{"action":"reply_only","items":[]}\n```',
                        }
                    }
                ]
            },
        )

    cfg = Settings.from_env(
        {
            "DATA_DIR": str(tmp_path / "mp_data"),
            "LLM_PROVIDER": "openai_compatible",
            "LLM_BASE_URL": "https://mock.api.local/v1",
            "LLM_API_KEY": "SYNTHETIC_TEST_mp_key_123",
        }
    )
    bridge = VisionBridge(settings=cfg, transport=httpx.MockTransport(ok_handler))
    app = create_app(settings=cfg, tts_provider=_FakeTTS(mp3_fixture), vision_bridge=bridge)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 1. Oversized Content-Length (> 32 MiB) fast-rejected with 413 before body read/spooling
        for endpoint in ("/api/chat", "/api/chat/submit"):
            cl_resp = await client.post(
                endpoint,
                content=b"tiny",
                headers={
                    "Content-Type": "multipart/form-data; boundary=----TestBoundary",
                    "Content-Length": str(MAX_MULTIPART_REQUEST_BYTES + 1),
                },
            )
            assert cl_resp.status_code == 413
            assert "exceeds maximum allowed size" in cl_resp.json()["detail"].lower()

        # 2. Streamed chunked body > 32 MiB (no Content-Length) short-circuited with 413
        chunks_yielded = 0
        chunk_size = 1024 * 1024  # 1 MiB
        boundary = b"----ChunkedLimitBoundary"

        async def oversized_stream():
            nonlocal chunks_yielded
            yield (
                b"--"
                + boundary
                + b'\r\nContent-Disposition: form-data; name="images"; filename="big.png"\r\n'
                b"Content-Type: image/png\r\n\r\n"
            )
            for _ in range(40):  # 40 MiB total if not short-circuited
                chunks_yielded += 1
                yield b"A" * chunk_size
            yield b"\r\n--" + boundary + b"--\r\n"

        chunked_resp = await client.post(
            "/api/chat/submit",
            content=oversized_stream(),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary.decode('ascii')}"},
        )
        assert chunked_resp.status_code == 413
        assert "exceeds maximum allowed size" in chunked_resp.json()["detail"].lower()
        assert chunks_yielded < 40, f"Expected stream to abort early, but yielded {chunks_yielded} MiB"

        # 3. > MAX_CHAT_IMAGES (11 files) rejected at Starlette multipart parser level with HTTP 400
        png_bytes = _make_valid_image_bytes("PNG")
        eleven_files = [
            ("images", (f"img_{i}.png", png_bytes, "image/png")) for i in range(11)
        ]
        too_many_resp = await client.post(
            "/api/chat/submit",
            data={"message": "too many"},
            files=eleven_files,
        )
        assert too_many_resp.status_code == 400
        assert "Too many uploaded files or malformed multipart form." in too_many_resp.json()["detail"]

        # 4. Header-valid truncated JPEG (passes Image.verify(), fails Image.load()) rejected with 400
        noisy = Image.effect_noise((128, 128), 50).convert("RGB")
        jpg_buf = io.BytesIO()
        noisy.save(jpg_buf, format="JPEG", quality=95)
        full_jpeg = jpg_buf.getvalue()
        truncated_jpeg = full_jpeg[: int(len(full_jpeg) * 0.7)]

        # Confirm our fixture actually passes verify() so this test guards img.load() specifically
        with Image.open(io.BytesIO(truncated_jpeg)) as verify_img:
            verify_img.verify()

        trunc_resp = await client.post(
            "/api/chat/submit",
            data={"message": "truncated"},
            files=[("images", ("truncated.jpg", truncated_jpeg, "image/jpeg"))],
        )
        assert trunc_resp.status_code == 400
        assert list((cfg.data_dir / "uploads").glob("*")) == []

        # 5. Truncated PNG (PngImagePlugin raises SyntaxError/EOFError/zlib.error/struct.error) rejected with 400
        trunc_png_resp = await client.post(
            "/api/chat/submit",
            data={"message": "truncated png"},
            files=[("images", ("truncated.png", png_bytes[:-5], "image/png"))],
        )
        assert trunc_png_resp.status_code == 400
        assert list((cfg.data_dir / "uploads").glob("*")) == []


def test_spa_static_resolver_rejects_redirected_frontend_parent(tmp_path: Path) -> None:
    """Regression: redirecting project_root/frontend via junction/symlink rejects GET / and GET /assets/..."""
    fake_root = tmp_path / "spa_parent_check"
    fake_root.mkdir()
    outside_frontend = tmp_path / "outside_frontend"
    outside_assets = outside_frontend / "dist" / "assets"
    outside_assets.mkdir(parents=True)
    (outside_frontend / "dist" / "index.html").write_text("<html>leaked</html>", encoding="utf-8")
    (outside_assets / "app.js").write_text("console.log('leaked');", encoding="utf-8")

    frontend_link = fake_root / "frontend"
    assert _create_dir_link(frontend_link, outside_frontend), "Failed to create frontend directory link"

    cfg = Settings(project_root=fake_root, data_dir=tmp_path / "spa_parent_data")
    mp3_fixture = _make_fixture_mp3(tmp_path / "voice.mp3")
    app = create_app(settings=cfg, tts_provider=_FakeTTS(mp3_fixture))
    with TestClient(app) as client:
        assert client.get("/").status_code == 404
        assert client.get("/index.html").status_code == 404
        assert client.get("/assets/app.js").status_code == 404


@pytest.mark.asyncio
async def test_session_reset_in_progress_blocks_concurrent_chat_and_recover_with_409(
    tmp_path: Path,
) -> None:
    """Regression: while reset awaits bridge.reset_session(), recover/submit/chat/status return 409."""
    mp3_fixture = _make_fixture_mp3(tmp_path / "voice.mp3")
    reset_entered = asyncio.Event()
    allow_reset_finish = asyncio.Event()

    stale_result = VisionChatResult(
        session_id="sess_pre_reset",
        prompt_id="prompt_pre_reset",
        reply_text="过期结果",
        clean_reply_text="过期结果",
        operation=QueueOperation(
            action="replace_queue",
            items=[{"display_text": "唔應該被撈回！", "note": "pre-reset"}],
        ),
    )

    class _SlowResetBridge:
        provider = "openai_compatible"
        base_url = "https://mock.api.local"
        model = "gpt-4o-mini"

        async def probe(self) -> dict[str, Any]:
            return {
                "provider": self.provider,
                "status": "configured",
                "configured": True,
                "reachable": False,
                "base_url": self.base_url,
                "model": self.model,
                "error": None,
            }

        def get_session_summary(self) -> dict[str, Any]:
            return {
                "provider": self.provider,
                "bound": True,
                "session_id": "sess_active",
                "base_url": self.base_url,
                "model": self.model,
                "created_at": "2026-01-01T00:00:00Z",
            }

        async def reset_session(self) -> dict[str, Any]:
            reset_entered.set()
            await allow_reset_finish.wait()
            return self.get_session_summary()

        async def collect_latest_completed_turn(
            self, session_id: str | None = None
        ) -> VisionTurnPollResult | None:
            return VisionTurnPollResult(
                state="completed",
                session_id="sess_pre_reset",
                prompt_id="prompt_pre_reset",
                result=stale_result,
            )

        async def submit_chat_turn(
            self,
            user_text: str,
            images: Any = (),
            current_queue: Any = (),
            fresh_session: bool = False,
        ) -> VisionSubmittedTurn:
            return VisionSubmittedTurn(
                session_id="sess_active",
                prompt_id="prompt_new",
                submitted_at="2026-01-01T00:00:01Z",
            )

        async def send_chat_turn(
            self,
            user_text: str,
            images: Any = (),
            current_queue: Any = (),
            fresh_session: bool = False,
        ) -> VisionChatResult:
            return stale_result

        async def poll_chat_turn(self, session_id: str, prompt_id: str) -> VisionTurnPollResult:
            return VisionTurnPollResult(
                state="completed",
                session_id=session_id,
                prompt_id=prompt_id,
                result=stale_result,
            )

    cfg = Settings.from_env({"DATA_DIR": str(tmp_path / "reset_gate_data")})
    app = create_app(
        settings=cfg,
        tts_provider=_FakeTTS(mp3_fixture),
        vision_bridge=_SlowResetBridge(),
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        reset_task = asyncio.create_task(client.post("/api/session/reset"))
        await asyncio.wait_for(reset_entered.wait(), timeout=2.0)

        recover_resp = await client.post("/api/chat/recover")
        assert recover_resp.status_code == 409
        assert "reset is in progress" in recover_resp.json()["detail"].lower()

        submit_resp = await client.post("/api/chat/submit", data={"message": "hello during reset"})
        assert submit_resp.status_code == 409
        assert "reset is in progress" in submit_resp.json()["detail"].lower()

        chat_resp = await client.post("/api/chat", data={"message": "hello during reset"})
        assert chat_resp.status_code == 409

        status_resp = await client.get(
            "/api/chat/status/prompt_pre_reset",
            params={"session_id": "sess_pre_reset"},
        )
        assert status_resp.status_code == 409

        allow_reset_finish.set()
        reset_resp = await reset_task
        assert reset_resp.status_code == 200
        assert reset_resp.json()["ok"] is True

        # Workspace must remain clean — old completed turn was NEVER applied
        ws_after = (await client.get("/api/workspace")).json()
        assert ws_after["queue"] == []
        assert ws_after["chat_history"] == []
        assert ws_after["pending_chat"] is None

        # After reset finishes, new submissions succeed cleanly
        post_reset_submit = await client.post("/api/chat/submit", data={"message": "after reset"})
        assert post_reset_submit.status_code == 200


@pytest.mark.asyncio
async def test_session_reset_clears_gate_when_initial_save_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If the initial workspace save fails inside reset, reset_in_progress MUST still clear."""
    mp3_fixture = _make_fixture_mp3(tmp_path / "reset_fail_clip.mp3")
    recoverable = VisionTurnPollResult(
        state="completed",
        session_id="sess_ok",
        prompt_id="prompt_recoverable_after_failed_reset",
        result=VisionChatResult(
            session_id="sess_ok",
            prompt_id="prompt_recoverable_after_failed_reset",
            reply_text="Recovered cleanly.",
            clean_reply_text="Recovered cleanly.",
            operation=QueueOperation(
                action="append_items",
                items=[{"display_text": "早晨！", "note": "早上好！"}],
            ),
        ),
    )

    class _RecoverableBridge:
        provider = "openai_compatible"
        session_file = None

        async def probe(self) -> dict:
            return {"provider": "openai_compatible", "status": "configured", "configured": True, "reachable": False}

        def get_session_summary(self) -> dict:
            return {"provider": "openai_compatible", "bound": True, "session_id": "sess_ok"}

        async def reset_session(self) -> dict:
            return {"session_id": "sess_new"}

        async def collect_latest_completed_turn(self, session_id=None) -> VisionTurnPollResult:
            return recoverable

    cfg = Settings.from_env({"DATA_DIR": str(tmp_path / "reset_fail_data")})
    app = create_app(
        settings=cfg,
        tts_provider=_FakeTTS(mp3_fixture),
        vision_bridge=_RecoverableBridge(),
    )

    real_save = WorkspaceStorage.save_workspace
    fail_once = {"armed": True}

    def flaky_save(self: WorkspaceStorage, state):
        if fail_once["armed"]:
            fail_once["armed"] = False
            raise OSError("simulated transient disk failure")
        return real_save(self, state)

    monkeypatch.setattr(WorkspaceStorage, "save_workspace", flaky_save)

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        failed_reset = await client.post("/api/session/reset")
        assert failed_reset.status_code == 500
        assert fail_once["armed"] is False

        # Storage is now healthy again; recover MUST succeed (not stuck in HTTP 409)
        recover_resp = await client.post("/api/chat/recover")
        assert recover_resp.status_code == 200, recover_resp.text
        data = recover_resp.json()
        assert data["recovered"] is True
        assert [item["display_text"] for item in data["queue"]] == ["早晨！"]
