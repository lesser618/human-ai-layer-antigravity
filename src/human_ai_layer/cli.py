"""Command-line interface (`hal`) for human-ai-layer."""

from __future__ import annotations

import argparse
import json
import sys

from .ambient.audio_ptt import PushToTalkAudioAdapter, capture_winmm_pcm16
from .ambient.hub import AmbientHub
from .config import AppConfig
from .daemon import HalDaemon
from .kernel import CognitiveKernel
from .models.base import ModelError
from .models.router import ModelRouter
from .protocol import IntentSignal, PrivacyTier
from .store import CommonGroundStore


def _cmd_doctor(cfg: AppConfig) -> int:
    hub = AmbientHub.from_config(cfg)
    router = ModelRouter.from_config(cfg)
    report = {
        "platform": {
            "os": cfg.os_name,
            "arch": cfg.machine_arch,
            "is_windows": cfg.is_windows,
            "is_arm64": cfg.is_arm64,
            "python": sys.version.split()[0],
        },
        "daemon": {
            "host": cfg.host,
            "port": cfg.port,
            "poll_seconds": cfg.poll_seconds,
            "compact_seconds": cfg.compact_seconds,
        },
        "default_privacy": cfg.default_privacy.value,
        "ambient_adapters": hub.describe(),
        "model_drivers": router.list_drivers(),
    }
    print(json.dumps(report, indent=2))
    return 0


def _cmd_models(cfg: AppConfig) -> int:
    router = ModelRouter.from_config(cfg)
    print(json.dumps(router.list_drivers(), indent=2))
    return 0


def _cmd_ambient(cfg: AppConfig) -> int:
    hub = AmbientHub.from_config(cfg)
    events = [ev.to_dict() for ev in hub.poll_all()]
    print(json.dumps({"events": events}, indent=2))
    return 0


def _cmd_ask(cfg: AppConfig, args: argparse.Namespace) -> int:
    router = ModelRouter.from_config(cfg)
    hub = AmbientHub.from_config(cfg)
    store = CommonGroundStore(cfg.db_path)
    kernel = CognitiveKernel(router=router, store=store)
    for ev in hub.poll_all():
        kernel.ingest(ev)

    privacy = PrivacyTier.LOCAL_ONLY if args.local_only else cfg.default_privacy
    meta = {"mcp_tool": args.mcp_tool} if getattr(args, "mcp_tool", None) else {}
    signal = IntentSignal(
        prompt=args.prompt,
        surface="cli",
        urgency=float(args.urgency),
        privacy=privacy,
        preferred_model=args.model,
        metadata=meta,
    )
    try:
        if getattr(args, "stream", False):
            for ev_name, payload in kernel.stream_intent(signal):
                if ev_name == "token":
                    print(payload["delta"], end="", flush=True)
                elif ev_name == "delta":
                    print()
                    if args.json:
                        print(json.dumps(payload, indent=2))
            return 0
        delta = kernel.handle_intent(signal)
    except ModelError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(delta.to_dict(), indent=2))
    else:
        print(f"[{delta.driver}:{delta.model} | {delta.channel.value} | {delta.latency_ms:.0f}ms]")
        print(delta.full_text)
    return 0


def _cmd_ptt(cfg: AppConfig, args: argparse.Namespace) -> int:
    adapter = PushToTalkAudioAdapter(enabled=cfg.enable_audio_ptt)
    adapter.start_ptt()
    pcm = capture_winmm_pcm16(duration_ms=args.duration_ms, sample_rate_hz=adapter.sample_rate_hz)
    if pcm:
        adapter.push_pcm_frame(pcm)
    ev = adapter.stop_ptt(transcript_hint=args.transcript_hint or "")
    if not args.ask:
        print(json.dumps(ev.to_dict(), indent=2))
        return 0
    prompt = str(ev.payload.get("transcript") or ev.summary)
    ask_ns = argparse.Namespace(
        prompt=prompt,
        model=None,
        local_only=True,
        urgency=0.75,
        json=args.json,
        stream=args.stream,
    )
    return _cmd_ask(cfg, ask_ns)


def _cmd_daemon(cfg: AppConfig) -> int:
    daemon = HalDaemon(cfg)
    print(
        f"human-ai-layer daemon listening on http://{cfg.host}:{cfg.port} "
        f"({cfg.os_name}/{cfg.machine_arch})"
    )
    daemon.serve_forever()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hal",
        description="Domain-agnostic Human-AI abstraction layer and ambient daemon.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="Inspect OS/arch, ambient adapters, and model drivers.")
    sub.add_parser("models", help="List configured Southbound model drivers.")
    amb = sub.add_parser("ambient", help="Poll ambient adapters once.")
    amb.add_argument("--once", action="store_true", help="Capture one snapshot and exit.")
    sub.add_parser("daemon", help="Start the local multi-surface daemon.")
    ask = sub.add_parser("ask", help="Send an IntentSignal through the kernel.")
    ask.add_argument("prompt", help="Prompt text.")
    ask.add_argument(
        "--model",
        default=None,
        help="Preferred driver name (ollama|gemini|anthropic|openai_compat|mcp).",
    )
    ask.add_argument("--mcp-tool", default=None, help="Target MCP tool name when using --model mcp.")
    ask.add_argument("--local-only", action="store_true", help="Block cloud model drivers.")
    ask.add_argument("--urgency", type=float, default=0.6, help="Urgency in [0.0, 1.0].")
    ask.add_argument("--stream", action="store_true", help="Stream tokens incrementally.")
    ask.add_argument("--json", action="store_true", help="Print full CognitiveDelta JSON.")
    ptt = sub.add_parser("ptt", help="Capture volatile-RAM push-to-talk audio and optionally ask.")
    ptt.add_argument("--duration-ms", type=int, default=1500, help="Capture duration in ms.")
    ptt.add_argument("--transcript-hint", default="", help="Optional local transcript text.")
    ptt.add_argument("--ask", action="store_true", help="Send LOCAL_ONLY intent after capture.")
    ptt.add_argument("--stream", action="store_true", help="Stream response tokens when --ask is set.")
    ptt.add_argument("--json", action="store_true", help="Print JSON output.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = AppConfig.from_env()
    if args.command == "doctor":
        return _cmd_doctor(cfg)
    if args.command == "models":
        return _cmd_models(cfg)
    if args.command == "ambient":
        return _cmd_ambient(cfg)
    if args.command == "daemon":
        return _cmd_daemon(cfg)
    if args.command == "ask":
        return _cmd_ask(cfg, args)
    if args.command == "ptt":
        return _cmd_ptt(cfg, args)
    return 2
