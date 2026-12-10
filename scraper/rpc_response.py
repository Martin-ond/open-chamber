"""RPC response and cleanup boundaries; never log response bodies or credentials."""
import json
import sys


class InvalidRPCResponse(ValueError):
    pass


def rpc_result(response):
    response.raise_for_status()
    if response.status_code == 204 or not response.content.strip():
        return None
    try:
        return response.json()
    except ValueError:
        raise InvalidRPCResponse('Nonempty RPC response is not valid JSON') from None


def cleanup(operation, action, errors=None):
    """Record cleanup failure separately; preserve any active exception/return value."""
    try:
        action()
    except Exception as exc:
        record={'cleanup':'failed','operation':operation,'error_type':type(exc).__name__}
        if errors is not None:
            errors.append(record)
        # A broken logging stream must not mask the primary operation either.
        try:
            print(json.dumps(record),file=sys.stderr)
        except Exception:
            pass
