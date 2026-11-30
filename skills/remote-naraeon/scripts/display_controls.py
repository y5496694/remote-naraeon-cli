"""Display operations negotiated with the device's advertised MCP tools."""

import time
import uuid

from narae_client import BridgeError, tool_failed
from screen_images import tool_object


ACTIONS = ("status", "wake", "lock", "keep-awake", "release-awake")
MAX_AWAKE_SECONDS = 3600
WAKE_IN_PROGRESS = {"queued", "waking", "waiting_for_pattern_grid", "waiting_for_pin_keypad",
                    "entering_registered_pin", "entering_registered_pattern", "confirming_unlock"}


def invoke(client, name, arguments, *, allow_error=False):
    result = client.request("tools/call", {"name": name, "arguments": arguments})
    if tool_failed(result):
        if allow_error:
            return {}
        raise BridgeError("기기가 화면 전원 요청을 거절했습니다. 운영자 위임과 기기 설정을 확인하세요.")
    return tool_object(result)


def enum_actions(catalog, name):
    schema = catalog.get(name, {}).get("inputSchema", {})
    return schema.get("properties", {}).get("action", {}).get("enum", [])


def display_state(source):
    fields = {target: source[key] for target, key in
              (("locked", "device_locked"), ("interactive", "interactive"), ("keyguard_locked", "keyguard_locked"))
              if type(source.get(key)) is bool}
    lease = source.get("keep_awake")
    if not isinstance(lease, dict):
        return fields
    if type(lease.get("active")) is bool:
        fields["awake_active"] = lease["active"]
    remaining = lease.get("remaining_seconds")
    if type(remaining) is int and 0 <= remaining <= MAX_AWAKE_SECONDS:
        fields["awake_remaining_seconds"] = remaining
    return fields


def operate(client, catalog, action, *, seconds=None, reason=None, wait=35):
    if action not in ACTIONS:
        raise BridgeError("지원하지 않는 화면 전원 명령입니다.")
    if action == "keep-awake":
        if type(seconds) is not int or not 1 <= seconds <= MAX_AWAKE_SECONDS:
            raise BridgeError(f"화면 유지 시간은 1~{MAX_AWAKE_SECONDS}초로 지정하세요.")
    elif seconds is not None:
        raise BridgeError("유지 시간은 keep-awake에만 사용할 수 있습니다.")
    if not {"narae_status", "phone_connection_status"} <= catalog.keys():
        raise BridgeError("기기의 화면 상태 조회 도구를 사용할 수 없습니다.")
    mode = invoke(client, "narae_status", {})
    phone = invoke(client, "phone_connection_status", {}, allow_error=True)
    unlock = mode.get("unlock")
    if not isinstance(unlock, dict):
        unlock = {}
    display = enum_actions(catalog, "narae_display")
    unlock_actions = enum_actions(catalog, "narae_unlock")
    delegated = mode.get("operator_control_approved") is True
    state = {
        "connected": mode.get("connected") is True,
        **{key: unlock[key] for key in ("locked", "interactive") if type(unlock.get(key)) is bool},
        "phone_ready": phone.get("ready") is True,
        "vision": phone.get("vision") if type(phone.get("vision")) is bool else None,
        "operator_approved": delegated,
        "supported": {
            "wake": all(name in unlock_actions for name in ("start", "status")),
            **{name: name.replace("-", "_") in display for name in ACTIONS[2:]},
        },
    }
    if action == "status":
        if "status" in display:
            metrics = invoke(client, "narae_display", {"action": "status"}, allow_error=True)
            state.update(display_state(metrics))
            support = metrics.get("support")
            if not isinstance(support, dict):
                support = {}
            for command, capability in (("lock", "lock"), ("keep-awake", "keep_awake"),
                                        ("release-awake", "keep_awake")):
                state["supported"][command] = state["supported"][command] and support.get(capability) is True
        return state
    if not state["connected"]:
        raise BridgeError("기기 연결이 준비되지 않았습니다.")
    if not state["supported"][action]:
        raise BridgeError("현재 기기의 나래온 MCP가 이 화면 전원 명령을 제공하지 않습니다.")
    if not delegated:
        raise BridgeError("기기에서 운영자 화면 제어 위임을 먼저 승인하세요.")
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 200:
        raise BridgeError("현재 사용자가 요청한 작업을 1~200자로 적어 주세요.")
    request = {"request_id": uuid.uuid4().hex, "reason": reason.strip()}
    if action == "wake":
        if state.get("locked") is False and state.get("interactive") is True:
            return {"state": "awake", "locked": False, "interactive": True, "verified": True}
        if not all(unlock.get(key) is True for key in ("configured", "enabled", "allow_remote")):
            raise BridgeError("기기에서 PIN·패턴 등록과 원격 입력 허용을 확인하세요.")
        result = invoke(client, "narae_unlock", {**request, "action": "start"})
        run = result.get("run_id")
        if isinstance(run, str) and run and len(run) <= 100:
            deadline = time.monotonic() + wait
            while result.get("state") in WAKE_IN_PROGRESS:
                if time.monotonic() >= deadline:
                    raise BridgeError("잠금 해제 결과를 확인하지 못했습니다. 상태를 먼저 확인하세요.")
                time.sleep(0.4)
                result = invoke(client, "narae_unlock", {"action": "status", "run_id": run})
        if result.get("locked") is False and result.get("interactive") is True:
            return {"state": "awake", "locked": False, "interactive": True, "verified": True}
        raise BridgeError("화면이 켜지고 잠금이 풀린 상태를 확인하지 못했습니다.")
    if seconds is not None:
        request["seconds"] = seconds
    result = invoke(client, "narae_display", {**request, "action": action.replace("-", "_")})
    fields = display_state(result)
    outcome = result.get("result")
    if action == "lock":
        if outcome not in {"locked_verified", "already_locked", "lock_unverified", "lock_requested"}:
            raise BridgeError("기기가 화면 잠금을 거절했습니다. 화면 상태에서 기기를 확인하세요.")
        verified = result.get("lock_verified") is True
    elif action == "keep-awake":
        if outcome != "keeping_awake" or fields.get("awake_active") is not True:
            raise BridgeError("기기의 화면 유지 시작을 확인하지 못했습니다.")
        verified = True
    else:
        if outcome != "released" or fields.get("awake_active") is not False:
            raise BridgeError("기기의 화면 유지 해제를 확인하지 못했습니다.")
        verified = True
    return {"requested": True, "verified": verified, "result": outcome, **fields}
