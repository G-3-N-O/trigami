"""`trigami share`: run the share listener from a terminal."""

from __future__ import annotations

import argparse
import json
import socket
import sys
import time
import unicodedata

from ..config import config_home
from ..registry import RegistryError, default_registry_path, find_registry_path, load_registry
from .host import ShareHost, firewall_line
from .pairing import PairingError
from .service import OWNER_NOTE
from .store import ShareError


def _plain(text: object) -> str:
    """Printable text only: no control characters, escape sequences or bidi overrides (names come from
    other computers)."""
    return "".join(ch for ch in str(text) if ch == "\n" or unicodedata.category(ch)[0] != "C")


def _idle_arg(text: str) -> int:
    """`--idle-minutes 25` or `--idle-minutes never` (stored as 0)."""
    if text.strip().lower() == "never":
        return 0
    try:
        return int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("use a number of minutes, or the word never") from None


def _key_pressed() -> bool:
    """True when the owner pressed Enter (or any key on Windows) in this terminal. Never blocks."""
    try:
        if not sys.stdin.isatty():
            return False
        if sys.platform == "win32":
            import msvcrt
            if msvcrt.kbhit():
                msvcrt.getwch()
                return True
            return False
        import select
        if select.select([sys.stdin], [], [], 0)[0]:
            sys.stdin.readline()
            return True
    except Exception:
        pass
    return False


def _show_code(svc) -> None:
    from .certs import fingerprint_prefix
    cur = svc.pairing.current()
    if cur is None:
        return
    c = cur["code"]
    print(f"\n  Pairing code: {c[:3]} {c[3:]}   (good for {cur['expires_in'] // 60} minutes, "
          f"{cur['tries_left']} tries)\n  This computer's ID: {fingerprint_prefix(svc.fingerprint)}\n", flush=True)


def share_main(argv: list[str], *, sleep=time.sleep, stop_after=None, poll_key=_key_pressed) -> int:
    p = argparse.ArgumentParser(prog="trigami share", description="Share this computer's local model with your "
                                                                  "other computers.")
    p.add_argument("--models", help="path to models.toml or models.json")
    p.add_argument("--model", help="the registry model to share (saved for next time)")
    p.add_argument("--bind", action="append", metavar="ADDRESS",
                   help="a specific LAN or Tailscale address to listen on (repeatable; never 0.0.0.0)")
    p.add_argument("--port", type=int, help="port to listen on (default 8765)")
    p.add_argument("--label", help="the name other computers see (default: this computer's name)")
    p.add_argument("--wake-start", metavar="JSON", help='start command as a JSON list, e.g. ["C:\\\\llama\\\\server.exe","-m","x.gguf"]')
    p.add_argument("--wake-stop", metavar="JSON", help="stop command as a JSON list")
    p.add_argument("--idle-minutes", type=_idle_arg, metavar="N|never",
                   help="stop the engine this many minutes (1 to 120) after the last question, or never "
                        "(only an engine this program started is ever stopped; default 10)")
    args = p.parse_args(argv)
    home = config_home()
    host = ShareHost(home)
    patch: dict = {}
    try:
        if args.model:
            patch["model"] = args.model
        if args.bind:
            patch["bind"] = args.bind
        if args.port is not None:
            patch["port"] = args.port
        if args.label:
            patch["label"] = args.label
        if args.idle_minutes is not None:
            patch["idle_minutes"] = args.idle_minutes
        for flag, key in ((args.wake_start, "wake_start"), (args.wake_stop, "wake_stop")):
            if flag is not None:
                patch[key] = json.loads(flag)
        cfg = host.store.save_config(patch) if patch else host.store.config()
        registry = load_registry(find_registry_path(args.models))
    except (ShareError, RegistryError, ValueError) as exc:
        print(f"error: {_plain(exc)}", file=sys.stderr)
        return 2
    if not cfg.get("model") or cfg["model"] not in registry:
        print(f"error: pick the model to share with --model NAME. Known: {', '.join(registry)}", file=sys.stderr)
        return 2
    if not cfg["bind"]:
        print("error: say which address to listen on with --bind ADDRESS (your LAN or Tailscale address; "
              "never 0.0.0.0).", file=sys.stderr)
        return 2
    label = cfg.get("label") or socket.gethostname().split(".")[0].upper()[:40]
    try:
        listening = host.start(registry[cfg["model"]], label=label, binds=cfg["bind"], port=cfg["port"],
                               wake_start=cfg["wake_start"], wake_stop=cfg["wake_stop"],
                               idle_minutes=cfg["idle_minutes"])
    except ShareError as exc:
        print(f"error: {_plain(exc)}", file=sys.stderr)
        return 2
    except ImportError:
        print("error: sharing needs the optional extra. Install it with: pip install \"trigami[share]\"",
              file=sys.stderr)
        return 2
    svc = host.service
    for a, port in listening:
        print(f"Sharing '{_plain(cfg['model'])}' on https://{a}:{port}")
    print(OWNER_NOTE)
    print("\nIf other computers cannot connect, this program has not changed your firewall. To allow them, run this "
          "in an administrator PowerShell:\n  " + firewall_line([a for a, _ in listening], listening[0][1]))
    svc.pairing.show_code()
    _show_code(svc)
    shown = svc.pairing.current()
    seq = 0
    try:
        while stop_after is None or time.monotonic() < stop_after:
            sleep(1.0)
            lines, seq = svc.pairing.events_since(seq)
            for line in lines:
                print(_plain(line), flush=True)
            cur = svc.pairing.current()
            if cur is None and shown is not None:
                # Closed (paired, expired or locked out). It stays closed until the owner asks again.
                print("Pairing is closed. Press Enter to show a new code, or Ctrl+C to stop sharing.", flush=True)
            if cur is None and poll_key():
                try:
                    svc.pairing.show_code()
                except PairingError as exc:
                    print(_plain(exc.message), flush=True)
                _show_code(svc)
                cur = svc.pairing.current()
            shown = cur
    except KeyboardInterrupt:
        pass
    finally:
        host.stop()
    return 0



def pair_main(argv: list[str], *, ask=input, backend=None) -> int:
    """`trigami pair [HOST] [--port N] [--code 123456] [--name MODEL]`"""
    from pathlib import Path

    from . import certs
    from .client import register_pairing, test_connection
    from .discovery import DiscoveryUnavailable, find_hosts
    from .pairing import PairError, client_pair
    from .store import DEFAULT_PORT, check_host
    p = argparse.ArgumentParser(prog="trigami pair", description="Use a model on another computer you own.")
    p.add_argument("host", nargs="?", help="the other computer's address (leave out with --find)")
    p.add_argument("--find", action="store_true", help="look for sharing computers on the network (needs zeroconf)")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--code", help="the 6-digit code the other computer is showing")
    p.add_argument("--name", help="what to call the model in your list")
    p.add_argument("--models", help="path to models.toml or models.json to add it to")
    p.add_argument("--device-name", help="how the other computer lists this one (default: this computer's name)")
    args = p.parse_args(argv)
    host, port = args.host, args.port
    try:
        if args.find or not host:
            try:
                hosts = find_hosts(backend=backend)
            except DiscoveryUnavailable as exc:
                print(f"error: {_plain(exc)}", file=sys.stderr)
                return 2
            if not hosts:
                print("No sharing computers found. Type the address instead: trigami pair ADDRESS", file=sys.stderr)
                return 2
            for i, h in enumerate(hosts, 1):
                print(f"  {i}. {_plain(h['name'])}  {h['address']}:{h['port']}")
            pick = hosts[0] if len(hosts) == 1 else hosts[int(ask("Which one? ").strip() or "1") - 1]
            host, port = pick["address"], pick["port"]
        host = check_host(host)
        code = args.code or ask("Pairing code shown on the other computer: ")
        print(f"Pairing with {_plain(host)}...", flush=True)
        result = client_pair(host, port, code, args.device_name or socket.gethostname().split(".")[0].upper())
        try:
            models_path = Path(find_registry_path(args.models))
        except RegistryError:
            models_path = Path(args.models) if args.models else default_registry_path()
        name = register_pairing(result, host=host, port=port, models_path=models_path, name=args.name)
    except (PairError, ShareError, ValueError, IndexError) as exc:
        print(f"error: {_plain(exc)}", file=sys.stderr)
        return 2
    except ImportError:
        print("error: pairing needs the optional extra. Install it with: pip install \"trigami[share]\"", file=sys.stderr)
        return 2
    print(f"Paired. The other computer ID: {certs.fingerprint_prefix(result.fingerprint)}")
    registry = load_registry(models_path)
    entry = registry[name]
    added = [name] + [n for n, e in registry.items() if e.pair == entry.pair and n != name]
    print("Added " + ("models " if len(added) > 1 else "model ") + ", ".join(f"'{n}'" for n in added)
          + f" to {models_path}. Testing the connection (this may wake the model)...", flush=True)
    out = test_connection(entry)
    print(_plain(out["detail"]))
    return 0 if out["ok"] else 1
