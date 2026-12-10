"""Unit and integration tests for pluggable VisionBridge and offline HTML / WeChat MP4 exporters."""

from __future__ import annotations

import asyncio
import io
import json
import re
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest
from mutagen.mp4 import MP4
from PIL import Image

from backend.config import Settings, get_ffmpeg_exe
from backend.html_exporter import export_offline_karaoke_html, safe_json_for_html_script
from backend.jyutping import annotate_jyutping
from backend.models import (
    CharTiming,
    KaraokeTimeline,
    QueueItem,
    SegmentTiming,
    SpeedTier,
    VoiceId,
)
from backend.mp4_exporter import (
    TARGET_MAX_BYTES,
    WECHAT_HARD_LIMIT_BYTES,
    CompressionProfile,
    Mp4ExportError,
    build_ass_karaoke_script,
    char_display_units,
    escape_ass_text,
    export_wechat_mp4,
    plan_compression_ladder,
    wrap_char_timings,
)
from backend.vision_bridge import (
    OFFLINE_HINT,
    VisionBridge,
    VisionBridgeError,
    _inspect_turn_progress,
    assert_loopback_origin,
    parse_manual_import,
    parse_queue_ops_from_reply,
    prepare_image_for_vision,
    redact_secret,
    sanitize_origin,
    strip_queue_ops_block,
)


def _generate_tone_mp3(path: Path, duration_s: float = 2.5) -> Path:
    ffmpeg_exe = get_ffmpeg_exe()
    proc = subprocess.run(
        [
            ffmpeg_exe,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:sample_rate=24000:duration={duration_s:.3f}",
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
    assert proc.returncode == 0, f"Failed to generate tone MP3: {proc.stderr}"
    return path


def _make_sample_timeline(title: str = "粵語日常練習") -> KaraokeTimeline:
    sentences = [
        ("你今日开会要唔要 OT 呀？", "你今天开会要不要加班呀？", 0, 1200, 1800),
        ("呢間茶餐廳嘅菠蘿油好正呀！", "这家茶餐厅的菠萝油很棒呀！", 1800, 2400, 2500),
    ]
    segments: list[SegmentTiming] = []
    total_ms = 0
    for seg_idx, (display_text, note, start_ms, end_ms, gap_end_ms) in enumerate(sentences):
        anns = annotate_jyutping(display_text)
        span = max(1, end_ms - start_ms)
        count = max(1, len(anns))
        chars = [
            CharTiming(
                char=ann.char,
                jyutping=ann.jyutping,
                start_ms=start_ms + round(span * i / count),
                end_ms=max(
                    start_ms + round(span * i / count),
                    start_ms + round(span * (i + 1) / count),
                ),
                is_word=ann.is_word,
            )
            for i, ann in enumerate(anns)
        ]
        segments.append(
            SegmentTiming(
                segment_index=seg_idx,
                item_id=f"item-{seg_idx + 1}",
                display_text=display_text,
                tts_text=display_text,
                note=note,
                speed=SpeedTier.slow,
                repeat_index=1,
                repeat_total=2,
                start_ms=start_ms,
                end_ms=end_ms,
                gap_end_ms=gap_end_ms,
                chars=chars,
            )
        )
        total_ms = max(total_ms, gap_end_ms)

    return KaraokeTimeline(
        version=1,
        title=title,
        voice=VoiceId.hiu_maan,
        speed=SpeedTier.slow,
        repeats=2,
        total_duration_ms=total_ms,
        segments=segments,
    )


def test_prepare_image_for_vision_resize_and_exif() -> None:
    # Oversized 3200x1600 RGBA image -> resized to <= 1600px JPEG
    big_img = Image.new("RGBA", (3200, 1600), (20, 120, 200, 255))
    buf = io.BytesIO()
    big_img.save(buf, format="PNG")
    out_bytes, out_name, out_media = prepare_image_for_vision(
        buf.getvalue(), "photo.png", "image/png"
    )
    assert out_name == "photo.jpg"
    assert out_media == "image/jpeg"
    with Image.open(io.BytesIO(out_bytes)) as resized:
        assert max(resized.size) <= 1600
        assert resized.mode == "RGB"

    # Small normal image passes through unchanged
    small_img = Image.new("RGB", (400, 300), (240, 240, 240))
    small_buf = io.BytesIO()
    small_img.save(small_buf, format="PNG")
    raw_small = small_buf.getvalue()
    p_bytes, p_name, p_media = prepare_image_for_vision(raw_small, "small.png", "image/png")
    assert p_bytes == raw_small
    assert p_name == "small.png"
    assert p_media == "image/png"


def test_parsers_redaction_and_loopback_validation() -> None:
    reply = (
        "已提取 2 句日常粵語：\n\n"
        "```cantonese-queue-ops\n"
        '{"action":"replace_queue","items":['
        '{"display_text":"早晨！","note":"早上好！"},'
        '{"display_text":"唔使唔該，慢慢行！","note":"不用客气，慢走！"}'
        "]}\n"
        "```"
    )
    op = parse_queue_ops_from_reply(reply)
    assert op.action == "replace_queue"
    assert len(op.items) == 2
    assert strip_queue_ops_block(reply) == "已提取 2 句日常粵語："

    manual_items = parse_manual_import(
        "1. 呢/嗰杯凍檸茶幾好飲。 | 这/那杯冻柠茶挺好喝。\n"
        "2. 噉(咁)，我哋聽日再傾啦！ | 那我们明天再聊吧！",
        split_slashes=True,
    )
    assert len(manual_items) == 3
    assert manual_items[0]["display_text"] == "呢杯凍檸茶幾好飲。"
    assert manual_items[1]["display_text"] == "嗰杯凍檸茶幾好飲。"
    assert manual_items[2]["tts_text"] == "咁，我哋聽日再傾啦！"

    assert redact_secret("Authorization: Bearer secret-xyz-123", "secret-xyz-123") == (
        "Authorization: Bearer [REDACTED]"
    )
    assert assert_loopback_origin("http://127.0.0.1:9001") == "http://127.0.0.1:9001"
    with pytest.raises(VisionBridgeError):
        assert_loopback_origin("https://example.com:443")
    with pytest.raises(VisionBridgeError):
        assert_loopback_origin("http://192.168.1.5:8000")


@pytest.mark.asyncio
async def test_vision_bridge_offline_mode(tmp_path: Path) -> None:
    cfg = Settings.from_env({"DATA_DIR": str(tmp_path)})
    bridge = VisionBridge(settings=cfg)
    assert bridge.provider == "offline"

    probe = await bridge.probe()
    assert probe["provider"] == "offline"
    assert probe["status"] == "offline"
    assert probe["configured"] is False
    assert probe["reachable"] is False
    assert probe["hint"] == OFFLINE_HINT

    with pytest.raises(VisionBridgeError) as exc_info:
        await bridge.submit_chat_turn("hello")
    assert exc_info.value.status_code == 503
    assert await bridge.collect_latest_completed_turn() is None


@pytest.mark.asyncio
async def test_vision_bridge_openai_compatible_async_flow_and_redaction(tmp_path: Path) -> None:
    captured_requests: list[dict[str, Any]] = []
    secret_key = "test-vision-secret-token-999"

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/chat/completions")
        assert request.headers.get("Authorization") == f"Bearer {secret_key}"
        body = json.loads(request.content.decode("utf-8"))
        captured_requests.append(body)
        if body.get("model") == "fail-model":
            return httpx.Response(401, text=f"Invalid key Bearer {secret_key}")
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": (
                                "已提取 1 句：\n```cantonese-queue-ops\n"
                                '{"action":"append_items","items":[{"display_text":"請問去地鐵站要行幾耐呀？","note":"请问去地铁站要走多久呀？"}]}\n'
                                "```"
                            ),
                        }
                    }
                ]
            },
        )

    cfg = Settings.from_env(
        {
            "DATA_DIR": str(tmp_path),
            "LLM_PROVIDER": "openai_compatible",
            "LLM_BASE_URL": "https://api.example.test/v1",
            "LLM_API_KEY": secret_key,
            "LLM_MODEL": "gpt-4o-mini",
        }
    )
    bridge = VisionBridge(settings=cfg, transport=httpx.MockTransport(handler))
    probe = await bridge.probe()
    assert probe["provider"] == "openai_compatible"
    assert probe["status"] == "configured"
    assert probe["configured"] is True
    assert probe["reachable"] is False
    assert probe["base_url"] == "https://api.example.test"
    assert probe["model"] == "gpt-4o-mini"
    assert probe["error"] is None

    img = Image.new("RGB", (2000, 1000), (255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")

    submitted = await bridge.submit_chat_turn(
        user_text="提取图片中全部粤语例句",
        images=[(buf.getvalue(), "page1.png", "image/png")],
        current_queue=[QueueItem(id="q1", display_text="早晨！")],
        fresh_session=True,
    )
    assert submitted.prompt_id.startswith("prompt_")

    # Poll until async task completes
    poll_res = None
    for _ in range(30):
        poll_res = await bridge.poll_chat_turn(submitted.session_id, submitted.prompt_id)
        if poll_res.state in ("completed", "failed"):
            break
        await asyncio.sleep(0.02)

    assert poll_res is not None
    assert poll_res.state == "completed"
    assert poll_res.result is not None
    assert poll_res.result.operation.action == "append_items"
    assert poll_res.result.operation.items[0]["display_text"] == "請問去地鐵站要行幾耐呀？"

    # Verify multimodal payload carried base64 JPEG data URI
    user_msg = captured_requests[0]["messages"][-1]
    assert isinstance(user_msg["content"], list)
    img_part = user_msg["content"][1]
    assert img_part["type"] == "image_url"
    assert img_part["image_url"]["url"].startswith("data:image/jpeg;base64,")

    # Recovery finds latest completed turn
    recovered = await bridge.collect_latest_completed_turn()
    assert recovered is not None
    assert recovered.prompt_id == submitted.prompt_id

    # Error path scrubs API key
    fail_bridge = VisionBridge(
        settings=cfg,
        model="fail-model",
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(VisionBridgeError) as fail_exc:
        await fail_bridge.send_chat_turn("hi", poll_interval_s=0.01)
    assert secret_key not in str(fail_exc.value)
    assert "[REDACTED]" in str(fail_exc.value)


@pytest.mark.asyncio
async def test_vision_bridge_optional_kimi_local_loopback(tmp_path: Path) -> None:
    expected_token = "local-loopback-token-abc"
    token_file = tmp_path / "kimi_tok.txt"
    token_file.write_text(expected_token, encoding="utf-8")

    turns_store: dict[str, list[dict[str, Any]]] = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            if self.headers.get("Authorization") != f"Bearer {expected_token}":
                self._send(401, {"code": 40101, "message": "unauthorized"})
                return
            path = urlsplit(self.path).path
            if path == "/api/v1/sessions":
                self._send(200, {"code": 0, "data": {"items": []}})
            elif path.endswith("/prompts"):
                self._send(200, {"code": 0, "data": {"active": None, "queued": []}})
            elif path.endswith("/turns"):
                sid = path.split("/")[4]
                self._send(200, {"code": 0, "data": {"turns": turns_store.get(sid, []), "has_more": False}})
            else:
                self._send(404, {"code": 40401, "message": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.headers.get("Authorization") != f"Bearer {expected_token}":
                self._send(401, {"code": 40101, "message": "unauthorized"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            path = urlsplit(self.path).path
            if path == "/api/v1/sessions":
                self._send(200, {"code": 0, "data": {"id": "sess_local_1"}})
            elif path.endswith("/prompts"):
                sid = path.split("/")[4]
                pid = body["prompt_id"]
                turns_store.setdefault(sid, []).append(
                    {
                        "ordinal": 1,
                        "status": "ended",
                        "items": [
                            {"type": "user_message", "prompt_ids": [pid]},
                            {
                                "type": "assistant_message",
                                "content": [
                                    {
                                        "type": "text",
                                        "text": '完成！\n```cantonese-queue-ops\n{"action":"replace_queue","items":[{"display_text":"唔使唔該，慢慢行！"}]}\n```',
                                    }
                                ],
                            },
                        ],
                    }
                )
                self._send(200, {"code": 0, "data": {"prompt_id": pid}})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        cfg = Settings.from_env(
            {
                "DATA_DIR": str(tmp_path / "data"),
                "KIMI_BASE_URL": f"http://127.0.0.1:{port}",
                "KIMI_TOKEN_FILE": str(token_file),
            }
        )
        bridge = VisionBridge(settings=cfg, project_root=tmp_path)
        assert bridge.provider == "kimi_local"
        probe = await bridge.probe()
        assert probe["status"] == "connected"
        assert probe["configured"] is True
        assert probe["reachable"] is True

        result = await bridge.send_chat_turn("测试", poll_interval_s=0.01)
        assert result.operation.action == "replace_queue"
        assert result.operation.items[0]["display_text"] == "唔使唔該，慢慢行！"
    finally:
        server.shutdown()
        server.server_close()


def test_offline_html_exporter_and_xss_safety(tmp_path: Path) -> None:
    mp3_path = _generate_tone_mp3(tmp_path / "clip.mp3", duration_s=1.2)
    timeline = _make_sample_timeline(title="</script><script>alert(1)</script>")
    out_html = tmp_path / "karaoke.html"

    export_offline_karaoke_html(mp3_path, timeline, out_html)
    html_text = out_html.read_text(encoding="utf-8")

    assert "data:audio/mpeg;base64," in html_text
    assert "http://" not in html_text
    assert "https://" not in html_text
    assert "</script><script>alert(1)" not in html_text
    assert safe_json_for_html_script({"x": "</script>"}).find("</script>") == -1


def test_wechat_mp4_exporter_codec_and_size_ladder(tmp_path: Path) -> None:
    mp3_path = _generate_tone_mp3(tmp_path / "clip.mp3", duration_s=2.5)
    timeline = _make_sample_timeline()

    assert escape_ass_text("a\\b{c}d\ne") == "a＼b｛c｝d e"
    assert char_display_units("粵") == 1.0
    assert char_display_units("A") == 0.55
    wrapped = wrap_char_timings(timeline.segments[0].chars, max_units=8.0)
    assert len(wrapped) >= 2

    ass_script = build_ass_karaoke_script(timeline)
    assert "Title: Cantonese Oral Studio Karaoke" in ass_script
    assert r"\kf" in ass_script

    ladder = plan_compression_ladder(120.0, target_max_bytes=TARGET_MAX_BYTES)
    assert len(ladder) == 4
    assert ladder[0].width == 720 and ladder[-1].width == 360

    assert WECHAT_HARD_LIMIT_BYTES == 10_000_000
    assert TARGET_MAX_BYTES == 9_400_000

    out_mp4 = tmp_path / "wechat_karaoke.mp4"
    report = export_wechat_mp4(mp3_path, timeline, out_mp4)
    assert out_mp4.is_file()
    assert 0 < report.size_bytes < WECHAT_HARD_LIMIT_BYTES
    assert report.width == 720 and report.height == 1280

    # Reject hard_limit_bytes exceeding decimal 10 MB cap
    with pytest.raises(ValueError, match="WECHAT_HARD_LIMIT_BYTES"):
        export_wechat_mp4(
            mp3_path,
            timeline,
            tmp_path / "over_cap.mp4",
            target_max_bytes=9_400_000,
            hard_limit_bytes=10 * 1024 * 1024,
        )

    # Verify container audio/video metadata via mutagen MP4
    mp4_meta = MP4(str(out_mp4))
    assert mp4_meta.info.length > 1.5

    # Verify impossible cap raises Mp4ExportError cleanly
    tiny_profile = CompressionProfile(
        name="tiny",
        width=360,
        height=640,
        fps=8,
        audio_bitrate_kbps=16,
        video_maxrate_kbps=16,
        video_bufsize_kbps=64,
        crf=38,
    )
    with pytest.raises(Mp4ExportError):
        export_wechat_mp4(
            mp3_path,
            timeline,
            tmp_path / "impossible.mp4",
            target_max_bytes=100,
            hard_limit_bytes=200,
            profiles=[tiny_profile],
        )


def test_settings_repr_redaction_timeout_validation_and_dotenv_parsing(tmp_path: Path) -> None:
    secret_val = "SYNTHETIC_TEST_api_key_value_998877"
    cfg = Settings.from_env(
        {
            "DATA_DIR": str(tmp_path / "data"),
            "LLM_API_KEY": secret_val,
            "LLM_TIMEOUT_S": "45.5",
            "CORS_ALLOW_ORIGINS": "http://127.0.0.1:5173/, http://localhost:5173",
        }
    )
    assert secret_val not in repr(cfg)
    assert secret_val not in str(cfg)
    assert cfg.llm_api_key == secret_val
    assert cfg.llm_timeout_s == 45.5
    assert cfg.cors_allow_origins == ("http://127.0.0.1:5173", "http://localhost:5173")

    # Reject NaN, Inf, -Inf, <= 0, > 1800, and non-numeric strings
    for bad_timeout in ("nan", "inf", "-inf", "0", "-10", "0.5", "1800.1", "not-a-num"):
        with pytest.raises(ValueError):
            Settings.from_env({"LLM_TIMEOUT_S": bad_timeout})

    for bad_float in (float("nan"), float("inf"), float("-inf"), 0.0, -1.0, 2000.0):
        with pytest.raises(ValueError):
            Settings(llm_timeout_s=bad_float)

    # .env quoted values with inline comments
    dotenv_ok = tmp_path / "good.env"
    dotenv_ok.write_text(
        'LLM_MODEL="gpt-4o-mini" # trailing comment\n'
        "LLM_BASE_URL='https://api.example.test/v1' # single quoted\n"
        'CORS_ALLOW_ORIGINS="http://127.0.0.1:5173" # dev origin\n',
        encoding="utf-8",
    )
    loaded = Settings.from_env(dotenv_path=dotenv_ok)
    assert loaded.llm_model == "gpt-4o-mini"
    assert loaded.llm_base_url == "https://api.example.test/v1"
    assert loaded.cors_allow_origins == ("http://127.0.0.1:5173",)

    # Invalid UTF-8 in .env raises clear ValueError
    dotenv_bad = tmp_path / "bad.env"
    dotenv_bad.write_bytes(b"LLM_MODEL=\xff\xfe\x00invalid\n")
    with pytest.raises(ValueError, match="Invalid UTF-8 encoding"):
        Settings.from_env(dotenv_path=dotenv_bad)


@pytest.mark.asyncio
async def test_vision_bridge_sanitized_origins_redact_before_truncate_and_reset_awaits(
    tmp_path: Path,
) -> None:
    # 1. sanitize_origin strips userinfo, path, query, fragment; formats IPv6; rejects invalid
    assert sanitize_origin("https://user:pass@api.example.test:8443/v1/chat?api_key=abc#frag") == (
        "https://api.example.test:8443"
    )
    assert sanitize_origin("http://[::1]:9000/secret?token=123") == "http://[::1]:9000"
    assert sanitize_origin("ftp://example.com") is None
    assert sanitize_origin("not-a-url") is None

    # 2. Rejected Kimi URL is never echoed in probe() or session summary
    bad_kimi_cfg = Settings.from_env(
        {
            "DATA_DIR": str(tmp_path / "kimi_bad"),
            "LLM_PROVIDER": "kimi_local",
            "KIMI_BASE_URL": "http://user:secretpass@evil.example:9999/private?token=leaked",
        }
    )
    bad_kimi = VisionBridge(settings=bad_kimi_cfg)
    bad_probe = await bad_kimi.probe()
    assert bad_probe["status"] == "misconfigured"
    assert bad_probe["base_url"] is None
    assert "secretpass" not in str(bad_probe)
    assert "evil.example" not in str(bad_probe)
    assert bad_kimi.get_session_summary()["base_url"] == ""

    # 3. Redact BEFORE truncate + scrub sk- / query tokens / Bearer in upstream errors & replies
    long_prefix = "x" * 285
    secret_key = "SYNTHETIC_TEST_secret_key_for_truncation_check"
    leaked_query_url = "https://api.example.test/v1?api_key=SYNTHETIC_TEST_query_secret_123"
    leaked_sk = "sk-SYNTHETIC_TEST_0123456789abcdef"

    async def error_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            500,
            text=f"{long_prefix} {secret_key} {leaked_query_url} {leaked_sk}",
        )

    err_cfg = Settings.from_env(
        {
            "DATA_DIR": str(tmp_path / "err_data"),
            "LLM_PROVIDER": "openai_compatible",
            "LLM_BASE_URL": "https://api.example.test/v1",
            "LLM_API_KEY": secret_key,
        }
    )
    err_bridge = VisionBridge(settings=err_cfg, transport=httpx.MockTransport(error_handler))
    with pytest.raises(VisionBridgeError) as err_exc:
        await err_bridge.send_chat_turn("test", poll_interval_s=0.01)
    err_str = str(err_exc.value)
    assert secret_key not in err_str
    assert "SYNTHETIC_TEST_secret_key" not in err_str
    assert "[REDACTED]" in err_str

    # Also verify assistant reply echoing secrets is scrubbed before persisting to session history
    async def reply_leak_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": f"Echoing {secret_key} and {leaked_sk}",
                        }
                    }
                ]
            },
        )

    reply_cfg = Settings.from_env(
        {
            "DATA_DIR": str(tmp_path / "reply_data"),
            "LLM_PROVIDER": "openai_compatible",
            "LLM_BASE_URL": "https://api.example.test/v1",
            "LLM_API_KEY": secret_key,
        }
    )
    reply_bridge = VisionBridge(settings=reply_cfg, transport=httpx.MockTransport(reply_leak_handler))
    reply_res = await reply_bridge.send_chat_turn("test", poll_interval_s=0.01)
    assert secret_key not in reply_res.reply_text
    assert leaked_sk not in reply_res.reply_text
    persisted_session = reply_bridge.session_file.read_text(encoding="utf-8")
    assert secret_key not in persisted_session
    assert leaked_sk not in persisted_session

    # Also test direct redact_secret on query tokens, Bearer, and sk-
    scrubbed = redact_secret(
        f"url={leaked_query_url} auth=Bearer SYNTHETIC_TEST_bearer_999999 key={leaked_sk}",
        secret_key,
    )
    assert "SYNTHETIC_TEST_" not in scrubbed
    assert scrubbed.count("[REDACTED]") == 3

    # 4. reset_session cancels AND awaits active OpenAI tasks before returning
    task_started = asyncio.Event()
    task_cancelled = False

    async def slow_handler(request: httpx.Request) -> httpx.Response:
        nonlocal task_cancelled
        task_started.set()
        try:
            await asyncio.sleep(10.0)
        except asyncio.CancelledError:
            task_cancelled = True
            raise
        return httpx.Response(200, json={"choices": [{"message": {"content": "late"}}]})

    reset_cfg = Settings.from_env(
        {
            "DATA_DIR": str(tmp_path / "reset_data"),
            "LLM_PROVIDER": "openai_compatible",
            "LLM_BASE_URL": "https://api.example.test/v1",
            "LLM_API_KEY": secret_key,
        }
    )
    reset_bridge = VisionBridge(settings=reset_cfg, transport=httpx.MockTransport(slow_handler))
    submitted = await reset_bridge.submit_chat_turn("hello")
    await asyncio.wait_for(task_started.wait(), timeout=2.0)
    active_task = reset_bridge._tasks[submitted.prompt_id]
    assert not active_task.done()

    await reset_bridge.reset_session()
    assert active_task.done()
    assert active_task.cancelled()
    assert task_cancelled is True
    assert reset_bridge._tasks == {}
    # Fresh session has no stale turns from cancelled task
    assert await reset_bridge.collect_latest_completed_turn() is None


@pytest.mark.asyncio
async def test_inspect_turn_progress_and_poll_kimi_redact_secret_straddling_preview_limit(
    tmp_path: Path,
) -> None:
    """Regression: secrets straddling the 159-char assistant_preview truncation boundary must never leak."""
    kimi_secret = "SYNTHETIC_TEST_kimi_preview_secret_987654"
    # Prefix of 145 chars + space puts kimi_secret across indices 146..187 (straddling index 159)
    leaking_text = f"{'a' * 145} {kimi_secret} tail"
    turn_payload = {
        "ordinal": 1,
        "status": "running",
        "items": [
            {"type": "user_message", "prompt_ids": ["p_straddle"]},
            {
                "type": "assistant_message",
                "content": [{"type": "text", "text": leaking_text}],
            },
        ],
    }

    # 1. Direct unit check on _inspect_turn_progress
    _tools, _reasoning, direct_preview = _inspect_turn_progress(
        turn_payload,
        prompt_id="p_straddle",
        secret=kimi_secret,
    )
    assert "SYNTHETIC_TEST_kimi" not in direct_preview
    assert kimi_secret not in direct_preview
    assert "[REDACTED]" in direct_preview
    assert len(direct_preview) <= 160

    # 2. End-to-end check through VisionBridge._poll_kimi_turn
    token_file = tmp_path / "kimi_tok.txt"
    token_file.write_text(kimi_secret, encoding="utf-8")

    async def kimi_mock_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/prompts"):
            return httpx.Response(200, json={"code": 0, "data": {"active": ["p_straddle"], "queued": []}})
        if request.url.path.endswith("/turns"):
            return httpx.Response(
                200,
                json={"code": 0, "data": {"turns": [turn_payload], "has_more": False}},
            )
        return httpx.Response(404, json={"code": 40401, "message": "not found"})

    cfg = Settings.from_env(
        {
            "DATA_DIR": str(tmp_path / "kimi_data"),
            "LLM_PROVIDER": "kimi_local",
            "KIMI_BASE_URL": "http://127.0.0.1:9988",
            "KIMI_TOKEN_FILE": str(token_file),
        }
    )
    bridge = VisionBridge(
        settings=cfg,
        project_root=tmp_path,
        transport=httpx.MockTransport(kimi_mock_handler),
    )
    poll_res = await bridge.poll_chat_turn("sess_1", "p_straddle")
    assert poll_res.state == "running"
    assert "SYNTHETIC_TEST_kimi" not in poll_res.assistant_preview
    assert kimi_secret not in poll_res.assistant_preview
    assert "[REDACTED]" in poll_res.assistant_preview


@pytest.mark.asyncio
async def test_malformed_ipv6_kimi_base_url_does_not_crash_vision_bridge(tmp_path: Path) -> None:
    """Regression: malformed bracketed IPv6 URLs must yield None/VisionBridgeError and misconfigured probe."""
    malformed = "http://[bad::url"
    assert sanitize_origin(malformed) is None
    with pytest.raises(VisionBridgeError):
        assert_loopback_origin(malformed)

    cfg = Settings.from_env(
        {
            "DATA_DIR": str(tmp_path / "malformed_ipv6_data"),
            "LLM_PROVIDER": "kimi_local",
            "KIMI_BASE_URL": malformed,
        }
    )
    bridge = VisionBridge(settings=cfg, project_root=tmp_path)
    status = await bridge.probe()
    assert status["provider"] == "kimi_local"
    assert status["status"] == "misconfigured"
    assert status["base_url"] is None
    assert status["reachable"] is False
    assert status["error"]
