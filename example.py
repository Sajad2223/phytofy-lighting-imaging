"""Send whole-percent channel requests to the ESP32 using only Python's standard library."""

import argparse
import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen


def request_json(base_url: str, path: str, fields: dict | None = None,
                 api_key: str = "", timeout: float = 60.0) -> dict:
    """Make one HTTP request. Do not retry writes after an uncertain response."""
    headers = {"Accept": "application/json"}
    if api_key:
        headers["X-API-Key"] = api_key
    data = None
    if fields is not None:
        data = urlencode(fields).encode("ascii")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    request = Request(base_url.rstrip("/") + path, data=data, headers=headers)
    try:
        with urlopen(request, timeout=timeout) as response:
            result = json.load(response)
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        message = f"ESP32 returned HTTP {error.code}: {detail}"
        try:
            failure = json.loads(detail)
        except json.JSONDecodeError:
            failure = None
        if (error.code == 409 and path.split("?", 1)[0] == "/api/lamp"
                and isinstance(failure, dict) and failure.get("result") == "not_commissioned"):
            message += (
                "\nThis lamp has no binding in the current ESP32 session. Bindings are cleared"
                " by an ESP32 restart. In interactive mode, type quit first; then run"
                " example.py with --host HOST --commission --lamp ID --serial SERIAL"
                " --address ADDRESS using the fixture's verified identity, and reopen the terminal."
            )
        raise RuntimeError(message) from error
    except (URLError, TimeoutError) as error:
        raise RuntimeError(f"Cannot reach ESP32: {error}. A timed-out write may have arrived.") from error
    if not isinstance(result, dict) or not result.get("ok"):
        raise RuntimeError(f"Unexpected ESP32 response: {result!r}")
    return result


def set_lamp_channels(base_url: str, lamp_id: int, uv: int, blue: int, green: int,
                      red: int, far_red: int, white: int, api_key: str = "") -> dict:
    """Set one logical lamp (1..6); always inspect result and lamp_confirmed."""
    if type(lamp_id) is not int or not 1 <= lamp_id <= 6:
        raise ValueError("lamp_id must be an integer from 1 to 6")
    levels = {"uv": uv, "blue": blue, "green": green, "red": red,
              "far_red": far_red, "white": white}
    if any(type(value) is not int or not 0 <= value <= 100 for value in levels.values()):
        raise ValueError("Each channel must be a whole percentage from 0 to 100")
    if sum(levels.values()) >= 300:
        raise ValueError("The sum of the six channel percentages must be strictly below 300")
    return request_json(base_url, "/api/lamp", {"lamp_id": lamp_id, **levels}, api_key)


def discover_lamps(base_url: str, api_key: str = "") -> dict:
    """Read fixture serials/addresses; discovery normally takes ten seconds."""
    return request_json(base_url, "/api/discover", {}, api_key)


def commission_lamp(base_url: str, lamp_id: int, serial: int, address: int,
                    api_key: str = "") -> dict:
    """Assign/verify one fixture and bind it to a local ID until ESP32 restart."""
    for name, value, maximum in (("lamp_id", lamp_id, 6), ("serial", serial, 0xFFFFFFFF),
                                  ("address", address, 247)):
        if type(value) is not int or not 1 <= value <= maximum:
            raise ValueError(f"{name} must be an integer from 1 to {maximum}")
    return request_json(base_url, "/api/commission",
                        {"lamp_id": lamp_id, "serial": serial, "address": address}, api_key)


def read_lamp_channels(base_url: str, lamp_id: int, api_key: str = "") -> dict:
    """Request a fresh PWM readback from one commissioned fixture."""
    if type(lamp_id) is not int or not 1 <= lamp_id <= 6:
        raise ValueError("lamp_id must be an integer from 1 to 6")
    return request_json(base_url, f"/api/lamp?lamp_id={lamp_id}", api_key=api_key)


def run_terminal(base_url: str, lamp_id: int, api_key: str = "") -> None:
    """Control an already commissioned lamp; send requests only on user commands."""
    help_text = (
        "Commands:\n"
        "  set UV BLUE GREEN RED FAR_RED WHITE   Set all six percentages\n"
        "  off                                  Set all six channels to zero\n"
        "  read                                 Read levels from the lamp\n"
        "  status                               Show ESP32 status\n"
        "  lamp N                               Select lamp 1..6\n"
        "  help                                 Show these commands\n"
        "  quit                                 Exit without changing the lights\n"
        "Use whole percentages 0..100; their sum must be below 300.\n"
        "Example: set 0 0 0 0 0 10  (white at 10%, other channels off)."
    )
    print(f"PHYTOFY terminal: {base_url}, lamp {lamp_id}")
    print(help_text)
    print("A confirmed write reports result=applied and lamp_confirmed=true.")
    try:
        while True:
            try:
                words = input(f"lamp {lamp_id}> ").split()
                if not words:
                    continue
                command = words[0].lower()
                if command in ("quit", "exit") and len(words) == 1:
                    break
                if command == "help" and len(words) == 1:
                    print(help_text)
                    continue
                if command == "lamp" and len(words) == 2:
                    selected = int(words[1])
                    if not 1 <= selected <= 6:
                        raise ValueError("Lamp ID must be from 1 to 6")
                    lamp_id = selected
                    print(f"Selected lamp {lamp_id}; it must already be commissioned.")
                    continue
                if command == "set" and len(words) == 7:
                    levels = [int(value) for value in words[1:]]
                    result = set_lamp_channels(base_url, lamp_id, *levels, api_key=api_key)
                elif command == "off" and len(words) == 1:
                    result = set_lamp_channels(base_url, lamp_id, 0, 0, 0, 0, 0, 0, api_key=api_key)
                elif command == "read" and len(words) == 1:
                    result = read_lamp_channels(base_url, lamp_id, api_key)
                elif command == "status" and len(words) == 1:
                    result = request_json(base_url, "/api/status", api_key=api_key)
                else:
                    raise ValueError("Unknown command or wrong number of values. Type help.")
                print(json.dumps(result, indent=2))
            except (ValueError, RuntimeError, OSError) as error:
                print(f"Error: {error}")
                print("No automatic retry. Use read to check the lamp after a failed request.")
    except (EOFError, KeyboardInterrupt):
        print()
    print("Session closed. No automatic off command was sent.")


def main() -> None:
    """Read status, send one request, or start the interactive terminal."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True, help="ESP32 IP or http://IP[:port]")
    parser.add_argument("--lamp", type=int, choices=range(1, 7))
    parser.add_argument("--levels", type=int, nargs=6,
                        metavar=("UV", "BLUE", "GREEN", "RED", "FAR_RED", "WHITE"))
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--discover", action="store_true", help="Read fixture serials and addresses")
    actions.add_argument("--commission", action="store_true", help="Bind --lamp to --serial and --address")
    actions.add_argument("--read", action="store_true", help="Read actual levels for --lamp")
    actions.add_argument("--interactive", action="store_true", help="Open a terminal for --lamp")
    parser.add_argument("--serial", type=int, help="Actual fixture serial returned by discovery")
    parser.add_argument("--address", type=int, help="Address to assign/verify, 1..247")
    args = parser.parse_args()
    if args.commission:
        if args.lamp is None or args.serial is None or args.address is None or args.levels is not None:
            parser.error("Use --commission --lamp ID --serial SERIAL --address ADDRESS")
    elif args.serial is not None or args.address is not None:
        parser.error("--serial and --address require --commission")
    elif args.discover:
        if args.lamp is not None or args.levels is not None:
            parser.error("--discover takes no --lamp or --levels")
    elif args.read:
        if args.lamp is None or args.levels is not None:
            parser.error("Use --read --lamp ID")
    elif args.interactive:
        if args.lamp is None or args.levels is not None:
            parser.error("Use --interactive --lamp ID")
    elif (args.lamp is None) != (args.levels is None):
        parser.error("Use --lamp and --levels together; omit both to read status")
    base_url = args.host if "://" in args.host else "http://" + args.host
    parsed = urlsplit(base_url)
    if (parsed.scheme != "http" or not parsed.hostname or parsed.path not in ("", "/")
            or parsed.query or parsed.fragment or parsed.username or parsed.password):
        parser.error("--host must be an ESP32 IP/hostname, optionally http:// and :port")
    api_key = os.environ.get("PHYTOFY_API_KEY", "")
    try:
        if args.interactive:
            run_terminal(base_url, args.lamp, api_key)
            return
        if args.discover:
            result = discover_lamps(base_url, api_key)
        elif args.commission:
            result = commission_lamp(base_url, args.lamp, args.serial, args.address, api_key)
        elif args.read:
            result = read_lamp_channels(base_url, args.lamp, api_key)
        elif args.lamp is None:
            result = request_json(base_url, "/api/status", api_key=api_key)
        else:
            result = set_lamp_channels(base_url, args.lamp, *args.levels, api_key=api_key)
        print(json.dumps(result, indent=2))
    except (ValueError, RuntimeError) as error:
        parser.exit(1, f"Error: {error}\n")


if __name__ == "__main__":
    main()
