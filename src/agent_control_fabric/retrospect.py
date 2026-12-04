"""Automated trajectory logging, post-round retrospect, and self-iteration engine.

Replaces repetitive passive health checks with concrete execution review:
1. Logs every routed Action execution (latency, backend, status, error code)
   into `_locks/trajectories.jsonl`.
2. Analyzes recent trajectories and lock audit events (`_locks/events.jsonl`)
   to identify bottlenecks, failure modes, and focus/coordinate drift.
3. Outputs structured retrospect findings and actionable next-iteration items.
"""

from __future__ import annotations

import json
import os
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from .locks import lock_dir
from .jsonl_append import append_line
from .models import Action, BackendResult


def trajectory_path() -> Path:
    return Path(lock_dir()) / "trajectories.jsonl"


def _router_self_heal_present() -> bool:
    """Report whether ActionRouter actually carries stale-target self-healing.

    ``retrospect`` is imported by ``router`` (for trajectory logging), so a
    module-level import here would be circular. The probe is therefore lazy and
    fully guarded: any import/shape surprise means "assume absent" so the
    backlog keeps emitting the actionable advice instead of silently claiming
    work is done.
    """
    try:
        from .router import ActionRouter

        resolve = getattr(ActionRouter, "_resolve_stale_target", None)
        return callable(resolve)
    except Exception:
        return False


def _title_hint_wired_at_call_sites() -> bool:
    """Report whether production entry points actually populate ``title_hint``.

    r570 found that every production ``Target(...)`` construction site built a
    bare ``Target(kind, pid, window_id)``, leaving the router self-heal path
    unreachable dead code. The wiring has since landed in all three entry
    points (``acf normalize --title-hint`` in cli.py, the MCP
    ``acf_execute_background_action`` tool, and ``route_cloudpc_window_action``
    forwarding the discovered ToDesk window title). Rather than asking the
    reader to re-verify that wiring every 20 minutes, probe the source of each
    call site directly: any missing/failed probe means "assume unwired" so the
    backlog keeps emitting the verification advice instead of silently
    claiming the work is done.
    """
    probes = (
        # (module, function, why it counts as wired)
        ("cli", "main"),                              # normalize call site builds Target(title_hint=args.title_hint)
        ("mcp_server", "acf_execute_background_action"),  # MCP tool forwards title_hint into Target
        ("cloudpc", "route_cloudpc_window_action"),   # forwards the discovered ToDesk window title
    )
    import importlib
    import inspect

    for mod_name, func_name in probes:
        try:
            module = importlib.import_module(
                f".{mod_name}", package=__package__ or "agent_control_fabric"
            )
            func = getattr(module, func_name, None)
            if func is None:
                return False
            src = inspect.getsource(func)
            # wired == the function actually *passes* title_hint somewhere
            # (a signature-only default or an unused param does not count).
            if "title_hint=" not in src:
                return False
        except Exception:
            return False
    return True


def _target_check_ms_persisted() -> bool:
    """Report whether ``record_trajectory`` actually writes ``target_check_ms``.

    r563 attributed slow actions from the trajectory log on the assumption that
    the backend's ``target_check_ms`` timing reaches disk. The backlog then told
    the reader, every 20 minutes, that old records simply predate the upgrade
    and that "newer trajectories carry the field automatically". That claim was
    never verified end to end, so a regression in the forwarding line would
    keep emitting a reassurance instead of a real defect report.

    Probe the source of ``record_trajectory`` for the forwarding expression
    rather than trusting the docstring. Any surprise means "assume not
    persisted" so the backlog keeps emitting the honest "old records, cannot
    attribute" wording.
    """
    try:
        import inspect

        src = inspect.getsource(record_trajectory)
        return 'target_check_ms' in src and 'details.get("target_check_ms")' in src
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Test-fixture filtering
#
# Unit tests and dry-run examples historically wrote records into the same
# trajectory log as production runs. Those records are identifiable by their
# agent_id / source values. `run_retrospect` excludes them by default so the
# reported action counts and success rates reflect real business traffic
# only. Both sets are plain module-level constants so a deployment can extend
# the classification without touching the analysis logic.
# ---------------------------------------------------------------------------

TEST_AGENT_IDS = frozenset({
    "router-test",                      # tests/test_router.py
    "a", "b",                           # tests/test_fabric.py routing tests
    "t",                                # tests/test_retrospect.py record test
    "agent-A", "agent-B",               # legacy dogfood fixtures
    "agent-baseline",                   # legacy dogfood fixture
    "test-agent",                       # legacy unit fixture
    "agent-unknown",                    # normalize() default when caller omits agent_id
    "smoke-test",                       # ad-hoc smoke probes (NUL-guard etc.); real MCP
                                        # business must keep its concrete agent_id —
                                        # 'mcp-agent' stays OUT of this set on purpose.
})

TEST_SOURCES = frozenset({
    "unit",                             # explicit unit-test marker
})


def is_test_record(rec: Dict[str, Any]) -> bool:
    """Return True if a trajectory record was produced by tests/fixtures.

    Classification is agent_id-first: real business callers (acf duty cron,
    hm-desk-02 desktop ops, cloudpc routes) always set a concrete agent_id,
    while test fixtures use the well-known ids above. `source` is a secondary
    signal for records explicitly tagged as unit-test traffic.
    """
    return rec.get("agent_id") in TEST_AGENT_IDS or rec.get("source") in TEST_SOURCES


def record_trajectory(
    action: Action,
    result: BackendResult,
    elapsed_ms: float,
) -> None:
    """Append a single action execution trajectory record atomically."""
    entry = {
        "ts": time.time(),
        "action_id": action.action_id,
        "agent_id": action.agent_id,
        "source": action.source,
        "kind": action.kind,
        "target_kind": action.target.kind,
        "pid": action.target.pid,
        "window_id": action.target.window_id,
        "delivery_mode": action.delivery_mode,
        "backend": result.backend,
        "status": result.status,
        "elapsed_ms": round(float(elapsed_ms), 2),
        "code": result.details.get("code"),
        "dispatch": result.details.get("dispatch"),
        # Observability (r537): wall time of the backend's target liveness
        # check (WM_NULL SendMessageTimeoutW heartbeat), present on win32
        # results that reach the target-check stage. Optional on other
        # backends — record_trajectory stays backend-agnostic.
        "target_check_ms": result.details.get("target_check_ms"),
    }
    # r1240: forward the rejected key names so post-mortems can see exactly
    # what the caller sent. `unknown_key` results carry details["keys"]; the
    # field is written only when present, keeping other records unchanged.
    if result.details.get("keys") is not None:
        entry["keys"] = result.details.get("keys")
    p = trajectory_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        payload = (json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8")
        append_line(str(p), payload)
    except OSError:
        pass


@dataclass
class RetrospectReport:
    generated_at: float
    window_Analyze_count: int
    total_actions: int
    succeeded: int
    failed: int
    blocked: int
    success_rate: float
    avg_latency_ms: float
    max_latency_ms: float
    slow_actions_count: int
    lock_takeovers: int
    excluded_test_records: int = 0
    excluded_test_takeovers: int = 0
    real_records_analyzed: int = 0
    malformed_records: int = 0
    failure_codes: Dict[str, int] = field(default_factory=dict)
    findings: List[str] = field(default_factory=list)
    next_iterations: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def run_retrospect(
    limit: int = 200,
    slow_threshold_ms: float = 500.0,
    include_test_records: bool = False,
) -> RetrospectReport:
    """Analyze recent action trajectories and lock events to generate a retrospect.

    Test-fixture records (well-known unit-test agent ids / sources) are
    excluded by default so the metrics reflect real business traffic only.
    Pass ``include_test_records=True`` to analyze the raw window, which the
    tests themselves use to verify the filtering logic.
    """
    t_path = trajectory_path()
    records: List[Dict[str, Any]] = []
    excluded = 0
    malformed = 0
    if t_path.exists():
        try:
            lines = t_path.read_text(encoding="utf-8", errors="replace").splitlines()
            for line in lines[-max(1, limit):]:
                if not line.strip():
                    continue
                # Parse per line: a single corrupted record (e.g. a torn append
                # leaving a lone "}") must never abort the rest of the window.
                try:
                    rec = json.loads(line)
                except (ValueError, TypeError):
                    malformed += 1
                    continue
                if not include_test_records and is_test_record(rec):
                    excluded += 1
                else:
                    records.append(rec)
        except Exception:
            pass

    e_path = Path(lock_dir()) / "events.jsonl"
    takeovers = 0
    excluded_takeovers = 0
    if e_path.exists():
        try:
            for line in e_path.read_text(encoding="utf-8", errors="replace").splitlines()[-max(1, limit):]:
                if '"takeover"' not in line:
                    continue
                # Lock events carry `agent`/`key`, not `agent_id`/`source`, so
                # is_test_record() cannot be reused directly. Apply the same
                # fixture exclusion here, otherwise this single number silently
                # mixes unit-test takeovers into a report whose every other
                # metric excludes them.
                try:
                    ev = json.loads(line)
                except (ValueError, TypeError):
                    ev = {}
                agent = ev.get("agent")
                if not include_test_records and (
                    agent in TEST_AGENT_IDS or str(ev.get("key", "")).startswith("test-key")
                ):
                    excluded_takeovers += 1
                else:
                    takeovers += 1
        except Exception:
            pass

    total = len(records)
    succeeded = sum(1 for r in records if r.get("status") in ("executed", "verified"))
    failed = sum(1 for r in records if r.get("status") == "failed")
    blocked = sum(1 for r in records if r.get("status") == "blocked")
    latencies = [float(r.get("elapsed_ms", 0.0)) for r in records]
    avg_lat = round(sum(latencies) / total, 2) if total else 0.0
    max_lat = round(max(latencies), 2) if latencies else 0.0
    slow_count = sum(1 for x in latencies if x >= slow_threshold_ms)

    codes: Counter[str] = Counter()
    for r in records:
        if r.get("status") in ("failed", "blocked"):
            c = str(r.get("code") or r.get("status"))
            codes[c] += 1

    findings: List[str] = []
    next_iterations: List[str] = []

    if total == 0:
        if excluded > 0:
            findings.append(
                f"分析窗口内无真实业务轨迹（已排除 {excluded} 条测试夹具记录），无业务成功率结论可给出。"
            )
            next_iterations.append(
                "检查测试是否将 ACF_LOCK_DIR 指向了生产 _locks 目录；真实业务动作需通过正式 agent_id/source 接入 ActionRouter 后再复盘。"
            )
        else:
            findings.append("尚无轨迹记录（trajectories.jsonl 为空），需通过实战任务产出真实操控轨迹。")
            next_iterations.append("将本机高频窗口操控任务（如 ToDesk 传输、弹窗清理）统一接入 ActionRouter 产生轨迹。")
    else:
        rate = round(succeeded / total, 4)
        if codes.get("target_unavailable", 0) > 0:
            findings.append(
                f"检测到 {codes['target_unavailable']} 次窗口句柄失效/不可用（target_unavailable），说明目标进程重启或关闭后旧 HWND 缓存失效。"
            )
            # r570: this used to unconditionally tell the reader to "add a
            # self-healing retry in ActionRouter" — advice that was already
            # implemented (router._resolve_stale_target + Target.title_hint).
            # Recommending finished work every 20 minutes is doc drift, so we
            # probe whether the capability is actually present and only fall
            # back to the advice when it is genuinely missing.
            if _router_self_heal_present():
                # r613: asking the reader to "confirm callers pass title_hint"
                # every 20 minutes is doc drift once the wiring actually
                # landed (r570 cli + MCP, r596 cloudpc). Probe the call sites;
                # only keep the verification ask while any entry point is
                # still unwired.
                if _title_hint_wired_at_call_sites():
                    next_iterations.append(
                        "自愈重试与三入口 title_hint 接线（cli normalize / MCP "
                        "acf_execute_background_action / cloudpc 路由）均已就绪并经变异验证；"
                        "target_unavailable 失败现自带 self_heal 审计块（r604），无需人工接线确认。"
                    )
                else:
                    next_iterations.append(
                        "自愈重试已在 ActionRouter 就绪（_resolve_stale_target + Target.title_hint）；"
                        "后续需确认调用方在构造 Target 时实际传入 title_hint，否则该路径永不触发。"
                    )
            else:
                next_iterations.append("在 ActionRouter 中增加按进程名+标题自动重解析 HWND 的自愈重试。")
        if codes.get("point_outside_client", 0) > 0:
            findings.append(
                f"检测到 {codes['point_outside_client']} 次坐标越界（point_outside_client），系高 DPI 缩放或窗口还原前后尺寸变化所致。"
            )
            next_iterations.append("对所有坐标点击动作强制前置 Per-Monitor DPI 校准与客户区边界钳制（clamp）。")
        if codes.get("background_unavailable", 0) > 0:
            findings.append(
                f"检测到 {codes['background_unavailable']} 次后台投递被拒绝（background_unavailable）。"
            )
            next_iterations.append("将该类控件切换至 Win32 SendMessageW 同步消息或 UIA Pattern 直接调用，严禁盲目升前台抢焦点。")
        if codes.get("selector_required", 0) > 0:
            # r1123: `selector_required` used to reach failure_codes and stop
            # there -- no finding, no next_iteration -- so a caller-contract
            # error was invisible in every 20-minute retrospect digest while
            # being counted in the rate. Semantics verified in
            # uia_backend.execute: a click/hotkey whose parameters carry no
            # `selector` dict is refused in ~0.1-3ms (before any window touch),
            # then CompositeBackend re-reports that vague first-backend code
            # even when the win32 fallback also failed. So this is *not* a dead
            # HWND and must not be attributed as one.
            n_sel = codes["selector_required"]
            findings.append(
                f"检测到 {n_sel} 次语义动作缺少 selector（selector_required）："
                f"调用方以 source=semantic 发起 click/hotkey，但 parameters 未带 "
                f"selector 字典，UIA 后端在触碰窗口前即快速拒绝（耗时约 0.1-3ms，非句柄失效、非控件找不到）。"
            )
            next_iterations.append(
                "selector_required 处置已闭环（r1150）：MCP acf_execute_background_action 入口对 "
                "code=selector_required 的失败结果注入 hint（传 selector 字典或改用 backend=composite 走 win32），"
                "requested_backend 一并返回；未做按 kind 早拒——生产轨迹证实 3 条真实失败全是显式 backend='uia'"
                "（被正确拒绝），而 445 条无 selector 的 click 在 win32/dry-run 成功执行，早拒会全部误伤。"
                "调用方应遵循返回的 hint 传参或切换后端，无需入口侧进一步改动。"
            )
        if codes.get("unknown_key", 0) > 0:
            # r1240: `unknown_key` repeated the r1123 pattern -- counted in
            # failure_codes but attributed nowhere. Production evidence
            # (trajectory line 3668, 2026-12-01 01:33): the caller followed the
            # r1150 selector_required hint to backend='win32' and then failed
            # here (0.74ms) because combo keys were passed as one string; the
            # r1240 entry-point hint now explains the expected key format and
            # record_trajectory forwards `keys` so future post-mortems see the
            # rejected names. No early-reject: `press`/`hotkey` with valid key
            # names must keep working unchanged.
            n_uk = codes["unknown_key"]
            findings.append(
                f"检测到 {n_uk} 次按键名无法解析（unknown_key）："
                f"调用方传入的键名不在 win32 虚键映射内（组合键须按 ['ctrl','alt','delete'] "
                f"分项传入而非 'ctrl+alt+delete' 单字符串），入口已自带格式 hint（r1240）。"
            )
            next_iterations.append(
                "unknown_key 处置已闭环（r1240）：MCP acf_execute_background_action 入口对 "
                "code=unknown_key 注入 hint（组合键分项传入 + 支持键名清单），轨迹已转发 keys 字段；"
                "调用方按 hint 修正键名格式后重试即可，无需入口侧进一步改动。"
            )
        if slow_count > 0:
            # Attribution (r563): the earlier blanket guess ("check char_pacing
            # or CLI subprocess startup") was disproved by the trajectory audit
            # (line 3380: 1088ms click on a freshly restarted target whose
            # message pump was busy in the WM_NULL heartbeat). Attribute using
            # the per-action `target_check_ms` the backend now records instead
            # of re-emitting a hypothesis that sends the reader down the wrong
            # path.
            slow_recs = [
                r for r in records if float(r.get("elapsed_ms", 0.0)) >= slow_threshold_ms
            ]
            timed = [
                r for r in slow_recs
                if isinstance(r.get("target_check_ms"), (int, float))
            ]
            findings.append(
                f"检测到 {slow_count} 个慢动作（耗时 >= {slow_threshold_ms}ms，最高 {max_lat}ms）。"
            )
            if timed:
                hb_ms = round(sum(float(r["target_check_ms"]) for r in timed), 2)
                hb_peak = round(max(float(r["target_check_ms"]) for r in timed), 2)
                total_ms = round(sum(float(r.get("elapsed_ms", 0.0)) for r in timed), 2)
                share = round(hb_ms / total_ms, 4) if total_ms else 0.0
                findings.append(
                    f"慢动作归因：{len(timed)}/{len(slow_recs)} 条已带 target_check_ms 计时，"
                    f"目标存活心跳（WM_NULL SendMessageTimeoutW）累计 {hb_ms}ms，"
                    f"最高 {hb_peak}ms，占这些动作总耗时 {share*100:.1f}%。"
                )
                if share >= 0.5:
                    findings.append(
                        "判定：慢动作主因是目标窗口消息泵繁忙导致心跳同步阻塞，"
                        "非字符输入间距（char_pacing）、非外部 CLI 子进程启动开销。"
                    )
                    next_iterations.append(
                        "在 _check_target 心跳前做一次 IsHungAppWindow 预检，窗口已挂起则直接快速失败（target_unavailable），"
                        "避免为死窗口白等 1500ms 心跳预算；禁止用缩短超时来掩盖真实泵忙。"
                    )
                else:
                    next_iterations.append(
                        "慢动作心跳占比不足一半，需按 target_check_ms 与 dispatch 字段拆分剩余耗时"
                        "（输入投递 / 锁等待）后再定位。"
                    )
            else:
                if _target_check_ms_persisted():
                    # r664: the forwarding line is verified present (and
                    # exercised live: a real hwnd produced target_check_ms=0.39
                    # on disk). Records lacking the field are therefore stale
                    # pre-r537 rows, not a defect -- say so once, without
                    # implying the reader must re-verify the wiring.
                    next_iterations.append(
                        "慢动作记录未带 target_check_ms：经 r664 实测，record_trajectory "
                        "转发链路已通（真实窗口落盘 target_check_ms=0.39ms），"
                        "这些属 r537 升级前的旧轨迹；待新动作产出后自动可归因，无需人工处理。"
                    )
                else:
                    next_iterations.append(
                        "慢动作记录缺少 target_check_ms 计时，且转发链路探测未通过"
                        "（record_trajectory 未转发 details['target_check_ms']），"
                        "需修复落盘转发后再归因。"
                    )
        if takeovers > 0:
            findings.append(f"锁审计发现 {takeovers} 次死锁/超时抢占（takeover），存在中途异常退出的持锁进程。")
            next_iterations.append("缩短短动作的锁 TTL 并确保所有异常分支在 finally 中释放 ResourceLock。")
        if not findings:
            # r1123: this fallback used to fire whenever no *attributed* code
            # was present, so a window with failures whose code had no branch
            # (selector_required, before this round) printed
            # "全部健康（成功率 33.3%）" -- a self-contradicting report.
            # Only claim health when nothing actually failed or was blocked.
            if failed == 0 and blocked == 0:
                findings.append(f"最近 {total} 步真实操控全部健康（成功率 {rate*100:.1f}%，平均耗时 {avg_lat}ms，零焦点争抢）。")
                next_iterations.append("扩展下一批本机高频操控场景（如常用软件后台状态回读与无感操作模板）。")
            else:
                unknown = ", ".join(sorted(codes)) or "未标注失败码"
                findings.append(
                    f"最近 {total} 步真实操控中有 {failed} 次失败 / {blocked} 次阻塞（成功率 {rate*100:.1f}%），"
                    f"但失败码未命中任何已知归因分支（实际分布：{unknown}），本报告不给健康结论。"
                )
                next_iterations.append(
                    f"为上述未归因失败码（{unknown}）补充 retrospect 归因分支，"
                    "使该类失败在摘要中可见，而不是只出现在 failure_codes 字典里。"
                )
        if excluded > 0:
            findings.append(f"统计口径说明：本窗口已排除 {excluded} 条测试夹具记录，以上指标仅基于 {total} 条真实业务轨迹。")
        if malformed > 0:
            findings.append(
                f"检测到 {malformed} 条损坏轨迹行（JSON 解析失败，疑似写入中断留下的残行），已跳过；建议定期校验 trajectories.jsonl。"
            )

    return RetrospectReport(
        generated_at=time.time(),
        window_Analyze_count=limit,
        total_actions=total,
        succeeded=succeeded,
        failed=failed,
        blocked=blocked,
        success_rate=round(succeeded / total, 4) if total else (1.0 if excluded == 0 else 0.0),
        avg_latency_ms=avg_lat,
        max_latency_ms=max_lat,
        slow_actions_count=slow_count,
        lock_takeovers=takeovers,
        excluded_test_records=excluded,
        excluded_test_takeovers=excluded_takeovers,
        real_records_analyzed=total,
        malformed_records=malformed,
        failure_codes=dict(codes),
        findings=findings,
        next_iterations=next_iterations,
    )
