"""The offline self-test for :mod:`super_agent.decide_watch` (P4-7-C).

Why this is its own module
--------------------------
``self_test`` was 760 lines of assertions and no runtime behaviour, inside a
module already far past the 300-line target (``tools/module_size.py``). The host
keeps the decisions, this file keeps the evidence - the same split
``ctx_gate_selftest`` and ``wss_bus_parts.self_test`` already use.

How it reaches the host
-----------------------
Every host name arrives as a **keyword argument**, so the body is the pre-move
body verbatim: the parameter names are the names it already used, and the
assertions read exactly as before. ``decide_watch.self_test`` is the thin entry
that passes them, and it stays the only entry point.

``DELIVERY_SINK`` is the one name that cannot be passed by value. The body
rebinds it 37 times and the code under test reads the *module global* of
``decide_watch``: a copied value would let every assertion pass against a list
nothing appends to. It therefore arrives as an accessor pair (``_sink`` reads,
``_set_sink`` writes) and remains one global in the host.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path


def run(
        *,
        _sink,
        _set_sink,
        DELIVERY_BURST_WINDOW_S,
        DELIVERY_FAKE_PREFIX,
        DELIVERY_MAX_PER_DAY,
        DELIVERY_PENDING_MAX,
        EXIT_FIXTURE_INVALID,
        EXIT_SELFTEST_FAILED,
        _ENQUEUE_IMPL,
        _append,
        _append_undelivered,
        _cfg,
        _cid_head_count,
        _date_of,
        _fresh,
        _project_of_repo,
        _prune_pending,
        _render_burst,
        _run_tick,
        _self_fixture,
        _selftest_rec,
        _sid_of,
        _worker_row,
        check_pending,
        configure,
        delivery_log,
        delivery_notify,
        enqueue_delivery,
        gate_allow_send,
        gate_check,
        gate_fixture,
        gate_sink,
        load_delivery_state,
        main,
        print_send_mode,
        resolve_recipients,
        retry_undelivered,
        scan_deliveries,
        send_mode,
        stats_roll,
) -> int:
    """A–O 十五项。全绿 rc=0；有用例失败 rc=EXIT_SELFTEST_FAILED。"""
    root = _cfg().self_test_root or Path(tempfile.mkdtemp(prefix="decide_watch_selftest_"))
    started = time.time()
    results: list[tuple[str, bool, str]] = []
    extras: list[tuple[str, bool, str]] = []
    saved_config = _cfg()
    os.environ["DELIVERY_NO_INJECT"] = "1"
    saved_sink = _sink()

    def check(tag: str, ok: bool, detail: str = "") -> None:
        results.append((tag, bool(ok), detail))

    def extra(tag: str, ok: bool, detail: str = "") -> None:
        """不计入主口径的补充反例（F-1／F-2／F-5／C-1…C-4／回归 8）。

        它们与 self-test 共用同一靶场与同一判据，但主口径只数 `check()` 的用例
        （`total = 33`），所以单独打印，失败也算自检失败。
        """
        extras.append((tag, bool(ok), detail))

    try:
        root = Path(root)
        _self_fixture(root)
        # 前置校验（S1 病灶的机判落点）
        if not (root / "sessions.json").is_file():
            delivery_log(f"夹具失败：{root / 'sessions.json'} 不存在（漏了 cp sessions.json）")
            return EXIT_FIXTURE_INVALID

        # ---------- A：ok=false 不算交付
        env = _fresh(root, [])
        _append(Path(env["ledger"]), _worker_row(999, ok=False))
        _set_sink([])
        _run_tick()
        check("A", len(_sink()) == 0, f"sink={len(_sink())}")

        # ---------- B：正常 worker comment ⇒ 恰好 1 条
        # 注意：用 dry=False 走**生产路径**（DELIVERY_SINK 非 None ⇒ 只记录，绝不外发）；
        # dry=True 按设计不落盘，会让 C 的精确键无从生效（M 反例守的正是这个语义）。
        env = _fresh(root, [])
        _append(Path(env["ledger"]), _worker_row(999, ok=True))
        _set_sink([])
        _run_tick(dry=False)
        check("B", len(_sink()) == 1, f"sink={len(_sink())}")

        # ---------- C：再跑一轮 ⇒ 0 条（精确键）
        _run_tick(dry=False)
        check("C", len(_sink()) == 1, f"sink={len(_sink())}")

        # ---------- D：pm 自己的 comment 不算交付
        env = _fresh(root, [])
        _append(Path(env["ledger"]), {"t": datetime.now().isoformat(timespec="seconds"),
                                      "role": "pm", "act": "comment",
                                      "repo": "owner/neutral_project",
                                      "issue": 999, "ok": True, "note": ""})
        _set_sink([])
        _run_tick()
        check("D", len(_sink()) == 0, f"sink={len(_sink())}")

        # ---------- E：全量台账上，一轮之内**每张单最多发一条首条**，其余并入汇总
        # 两条旧口径都不能再用：`no_cooldown`／`no_merge` 是兼容形参（ISS-83 删了那两条
        # 条件），而 E-2b 之后没有 `cid:` 的行不投递。所以等价式的右边改成
        # 「带 cid 证据的**不同单号**个数」——每张单第一条立即发，正是本轮发送数。
        _fresh(root, copy_full_ledger=True)
        heads = _cid_head_count(root / "ledger.jsonl")
        _set_sink([])
        st = load_delivery_state()
        # E 现在**不给强制开关**：本条要验的是「没强制时，一轮内每单只发首条」，
        # 而归一后的强制开关会把三处抑制一起跳过（`force_send` 语义），
        # 那样每条 cid 各发一条、`sent` 恒等于行数，这一条就退化成数行数了。
        sent = scan_deliveries(st, dry=True, now=time.time(), force_replay=True)
        check("E", sent == heads, f"sent={sent} cid_heads={heads}")

        # ---------- F：1h 无收据 ⇒ 升级
        _fresh(root, [])
        _set_sink([])
        st = load_delivery_state()
        st["baseline_established"] = True
        st["pending"] = {"dl-f": {"repo": "owner/neutral_project", "issue": 999,
                                  "project": "neutral_project",
                                  "evidence": "cid:1", "worker_name": "wk-f",
                                  "nudge_ts": time.time() - 7200, "escalated": False}}
        res = check_pending(st, dry=True, now=time.time())
        check("F", res["escalations"] == 1, f"escalations={res['escalations']}")

        # ---------- G：有 pm comment 收据 ⇒ 0 升级
        now = time.time()
        _fresh(root, [{"t": datetime.fromtimestamp(now - 3600).isoformat(timespec="seconds"),
                       "role": "pm", "act": "comment",
                       "repo": "owner/neutral_project", "issue": 999,
                       "ok": True, "note": ""}])
        _set_sink([])
        st = load_delivery_state()
        st["baseline_established"] = True
        st["pending"] = {"dl-g": {"repo": "owner/neutral_project", "issue": 999,
                                  "project": "neutral_project",
                                  "evidence": "cid:2", "worker_name": "wk-g",
                                  "nudge_ts": now - 7200, "escalated": False}}
        res = check_pending(st, dry=True, now=now)
        check("G", res["escalations"] == 0, f"escalations={res['escalations']}")

        # ---------- H：空跑 3 轮 ⇒ 0 条、非心跳日志 0 行
        env = _fresh(root, [])
        _set_sink([])
        logp = root / "delivery_watch.log"
        before = logp.read_text(encoding="utf-8").count("[DELIVERY]") if logp.is_file() else 0
        for _ in range(3):
            _run_tick()
        after = logp.read_text(encoding="utf-8").count("[DELIVERY]") if logp.is_file() else 0
        noisy = after - before
        check("H", len(_sink()) == 0 and noisy == 0, f"sink={len(_sink())} log+={noisy}")

        # ---------- I：尾半行不算一行、不崩、parse_errors+1
        env = _fresh(root, [])
        led = Path(env["ledger"])
        _append(led, _worker_row(998))
        with led.open("a", encoding="utf-8") as fh:
            fh.write('{"role": "worker", "act": "com')     # 无换行 ⇒ 半行
        _set_sink([])
        st = load_delivery_state()
        sent = scan_deliveries(st, dry=True, now=time.time())
        partial_ok = (st.get("pending_partial") or "") == '{"role": "worker", "act": "com'
        errs = int((st.get("stats") or {}).get("parse_errors") or 0)
        check("I", sent == 1 and partial_ok and errs >= 1,
              f"sent={sent} partial={partial_ok} parse_errors={errs}")

        # ---------- J：空状态文件 {} ⇒ 0 条（五路重建）
        _fresh(root, copy_full_ledger=True)
        (root / "delivery_watch_state.json").write_text("{}", encoding="utf-8")
        _set_sink([])
        _run_tick()
        check("J", len(_sink()) == 0, f"sink={len(_sink())}")

        # ---------- K：只有 pm bind ⇒ 仍升级（bind 不算收据）
        now = time.time()
        _fresh(root, [{"t": datetime.fromtimestamp(now - 3600).isoformat(timespec="seconds"),
                       "role": "pm", "act": "bind",
                       "repo": "owner/neutral_project", "issue": 999,
                       "ok": True, "note": ""}])
        _set_sink([])
        st = load_delivery_state()
        st["baseline_established"] = True
        st["pending"] = {"dl-k": {"repo": "owner/neutral_project", "issue": 999,
                                  "project": "neutral_project",
                                  "evidence": "cid:3", "worker_name": "wk-k",
                                  "nudge_ts": now - 7200, "escalated": False}}
        res = check_pending(st, dry=True, now=now)
        check("K", res["escalations"] == 1, f"escalations={res['escalations']}")

        # ---------- L：+08:00 行能正确判定（不抛 TypeError）
        now = time.time()
        ts_plus = (datetime.fromtimestamp(now - 3600).strftime("%Y-%m-%dT%H:%M:%S") + "+08:00")
        _fresh(root, [{"t": ts_plus, "role": "pm", "act": "comment",
                       "repo": "owner/neutral_project", "issue": 999,
                       "ok": True, "note": ""}])
        _set_sink([])
        st = load_delivery_state()
        st["baseline_established"] = True
        st["pending"] = {"dl-l": {"repo": "owner/neutral_project", "issue": 999,
                                  "project": "neutral_project",
                                  "evidence": "cid:4", "worker_name": "wk-l",
                                  "nudge_ts": now - 7200, "escalated": False}}
        try:
            res = check_pending(st, dry=True, now=now)
            ok = res["escalations"] == 0
            detail = f"escalations={res['escalations']}"
        except TypeError as exc:
            ok, detail = False, f"TypeError: {exc}"
        check("L", ok, detail)

        # ---------- M：dry-run 不落盘 ⇒ 之后再跑仍发 1 条
        env = _fresh(root, [])
        _append(Path(env["ledger"]), _worker_row(997))
        _set_sink([])
        _run_tick(dry=True)
        first = len(_sink())
        _run_tick(dry=False)
        second = len(_sink())
        check("M", first == 1 and second == 2, f"dry={first} after-real={second}")

        # ---------- N：熔断停该单，其它单照发
        now = time.time()
        _fresh(root, [])
        _set_sink([])
        st = load_delivery_state()
        st["baseline_established"] = True
        st["breakers"] = {"owner/neutral_project#999":
                          {"date": _date_of(now), "count": 4, "enabled": False}}
        r_blocked = {"v": 1, "project": "neutral_project",
                     "repo": "owner/neutral_project", "issue": 999,
                     "worker_name": "w", "worker_session": "", "pm_key": "pm-x",
                     "pm_sid": "", "kind": "comment", "evidence": "cid:n1",
                     "ledger_line": 1, "detected_ts": now, "dl_id": "dl-n1"}
        r_other = {**r_blocked, "issue": 1000, "evidence": "cid:n2", "dl_id": "dl-n2"}
        s1 = enqueue_delivery(st, r_blocked, dry=True, now=now)
        s2 = enqueue_delivery(st, r_other, dry=True, now=now)
        check("N", s1 == 0 and s2 == 1, f"blocked={s1} other={s2}")

        # ---------- V：同单同号、不同 cid 的两条交付必须都发得出去
        # `cid:57` 与 `cid:57b` 只差尾部，是两条不同交付。去重键若只取冒号后半段
        # 或做了前缀裁剪，第二条会被当重放静默丢弃 ⇒ `dedup_skips` 悄悄 +1
        # 而消息永远不发。**这是回归护栏，不是缺陷修复**：改前那一行
        # `f"{key}#{rec['evidence']}"` 本来就保留完整 evidence（ISS-92 P1-1
        # 复核结论），它防的是**将来有人把前缀切掉**。
        # ISS-83 起 `ledger:` 形态不再进投递（E-2b），所以两个形态都用 `cid:`。
        now = time.time()
        _fresh(root, [])
        _set_sink([])
        st = load_delivery_state()
        st["baseline_established"] = True
        base = {"v": 1, "project": "neutral_project",
                "repo": "owner/neutral_project", "issue": 57,
                "worker_name": "w", "worker_session": "", "pm_key": "pm-x",
                "pm_sid": "", "kind": "comment", "ledger_line": 57,
                "detected_ts": now}
        ra = {**base, "evidence": "cid:57", "dl_id": "dl-v1"}
        rb = {**base, "evidence": "cid:v1-57", "dl_id": "dl-v2"}
        v1 = enqueue_delivery(st, ra, dry=True, now=now)
        # 第 2 条放在窗外：这条测的是**去重键**（两条不同 evidence 不是重放），
        # 窗内合并由 A-新／F-1 覆盖，混在一起会让两个判据互相掩盖。
        v2 = enqueue_delivery(st, rb, dry=True, now=now + DELIVERY_BURST_WINDOW_S + 1)
        seen_keys = set((st.get("seen") or {}))
        two_keys = len(seen_keys) == 2
        check("V", v1 == 1 and v2 == 1 and two_keys,
              f"cid={v1} cid2={v2} seen_keys={len(seen_keys)}")

        # ---------- O：跨日自动解除熔断并写日志
        now = time.time()
        _fresh(root, [])
        st = load_delivery_state()
        st["breakers"] = {"a#1": {"date": "2000-01-01", "count": 4, "enabled": False}}
        st["stats"] = {"date": "2000-01-01"}
        tripped = stats_roll(st, now)
        check("O", tripped == ["a#1"] and st["breakers"] == {},
              f"tripped={tripped} breakers={st['breakers']}")

        # ---------- P：空 ledger 建基线 → 追加一行 ok=true ⇒ 必须发 1 条
        # （U2 退修：空台账是**正常状态**，不得每轮重建）
        env = _fresh(root, [])
        led = Path(env["ledger"])
        _set_sink([])
        r1 = _run_tick(dry=False)                      # 空台账：建基线、0 条
        b1 = Path(root / "delivery_watch.log").read_text(encoding="utf-8").count("baseline rebuilt") \
            if (root / "delivery_watch.log").is_file() else 0
        _append(led, _worker_row(996, ok=True))
        r2 = _run_tick(dry=False)
        b2 = Path(root / "delivery_watch.log").read_text(encoding="utf-8").count("baseline rebuilt") \
            if (root / "delivery_watch.log").is_file() else 0
        check("P", r1["sent"] == 0 and r2["sent"] == 1 and b2 == b1,
              f"empty={r1['sent']} after_append={r2['sent']} rebuilt={b2 - b1}")

        # ---------- Q：正常跑几轮 → 截断为 0 → 追加一行 ⇒ 必须发 1 条且只重建一次
        env = _fresh(root, [])
        led = Path(env["ledger"])
        _set_sink([])
        _append(led, _worker_row(995, ok=True))
        _run_tick(dry=False)                            # 正常消费 1 条
        _run_tick(dry=False)                            # 空跑
        logp = root / "delivery_watch.log"
        before = logp.read_text(encoding="utf-8").count("baseline rebuilt") if logp.is_file() else 0
        led.write_text("", encoding="utf-8")            # 模拟 logrotate 截断
        _run_tick(dry=False)                            # 这一轮重建一次
        after1 = logp.read_text(encoding="utf-8").count("baseline rebuilt") if logp.is_file() else 0
        _set_sink([])
        _append(led, _worker_row(994, ok=True))
        r = _run_tick(dry=False)
        after2 = logp.read_text(encoding="utf-8").count("baseline rebuilt") if logp.is_file() else 0
        check("Q", (after1 - before) == 1 and (after2 - after1) == 0 and r["sent"] == 1,
              f"rebuilt={after1 - before}→{after2 - after1} sent={r['sent']}")

        # ---------- R：DELIVERY_FIXTURE=1 不设 SINK ⇒ 拒绝运行（rc=6）
        # P2-1（V1 补修）：不只验 gate_check() 非空，**真跑 main() 断言 rc==6**。
        import io
        from contextlib import redirect_stderr
        os.environ["DELIVERY_FIXTURE"] = "1"
        os.environ.pop("DELIVERY_SEND_SINK", None)
        err = gate_check()
        buf = io.StringIO()
        try:
            with redirect_stderr(buf):
                rc_main = main(["--once", "--wait", "1"])
        finally:
            os.environ.pop("DELIVERY_FIXTURE", None)
        rc_ok = (rc_main == EXIT_FIXTURE_INVALID == 6)
        check("R", bool(err) and rc_ok,
              f"gate_check={'有错' if err else '空'} main_rc={rc_main}（期望 6）")

        # ---------- S：FIXTURE=1 + SINK ⇒ resolve 出假 sid，真发 0
        sink_path = root / "sent_gate.jsonl"
        try:
            sink_path.unlink()
        except OSError:
            pass
        os.environ["DELIVERY_FIXTURE"] = "1"
        os.environ["DELIVERY_SEND_SINK"] = str(sink_path)
        os.environ.pop("DELIVERY_ALLOW_SEND", None)
        saved_mem_sink = _sink()
        try:
            # 用**真实** sessions.json（含真 sid）来证明"夹具强制换假"
            source = _cfg().fixture_sessions_path
            if source is None:
                raise RuntimeError("未注入自检夹具 sessions，拒绝读生产状态")
            shutil.copyfile(source, root / "sessions.json")
            sess = json.loads((root / "sessions.json").read_text(encoding="utf-8"))
            # 本项目 PM 就摆在 sessions.json 里；夹具必须只选它并改成假 sid，
            # 不得因为 supervisor 也存在而改投 supervisor。
            bare = "pm-" + _project_of_repo("owner/neutral_project")
            sess[bare] = {"id": "session_00000000-1111-2222-3333-444444444444"}
            (root / "sessions.json").write_text(json.dumps(sess, ensure_ascii=False),
                                               encoding="utf-8")
            recips = resolve_recipients("owner/neutral_project")
            names = [n for n, _s in recips]
            bare_present = _sid_of(sess, bare) != ""
            only_pm = names == [bare]
            all_fake = bool(recips) and all(s.startswith(DELIVERY_FAKE_PREFIX) for _n, s in recips)
            fake_rewrite_ok = bare_present and only_pm and all_fake
            # 关掉内存 sink，强制走**真实的闸路径**（fixture ⇒ 只写 sink，不 spawn）
            _set_sink(None)
            spawned = []
            orig_run = subprocess.run

            def spy_run(*a, **kw):
                spawned.append(a[0] if a else kw.get("args"))
                return orig_run(*a, **kw)
            subprocess.run = spy_run
            try:
                sent_ok = delivery_notify(recips[0][1] if recips else "", "【收单】selftest-S", False) \
                    if recips else False
            finally:
                subprocess.run = orig_run
            sink_lines = 0
            if sink_path.is_file():
                sink_lines = len([l for l in sink_path.read_text(encoding="utf-8").splitlines() if l.strip()])
            spawned_sess = [c for c in spawned if "injected transport" in str(c)]
        finally:
            _set_sink(saved_mem_sink)
            for k in ("DELIVERY_FIXTURE", "DELIVERY_SEND_SINK"):
                os.environ.pop(k, None)
            _self_fixture(root)                       # 恢复假 sessions
        check("S", fake_rewrite_ok and sent_ok and sink_lines >= 1 and not spawned_sess,
              f"bare_present={bare_present} only_pm={only_pm} "
              f"sink_lines={sink_lines} notify={sent_ok} spawned={len(spawned_sess)}")

        # ---------- T（V1 补修）：state 缺 `offset` 键 ＋ 台账 5 行 ok=true
        # ⇒ **必须重建基线、发 0 条**（不许回放 5 条）。
        # 旧写法 `"offset" not in st` 是死代码（_default_state 预填 0），T 会红。
        env = _fresh(root, [])
        led = Path(env["ledger"])
        for i in range(5):
            _append(led, _worker_row(993, ok=True, note=f"cid:v1-{i}"))
        (root / "delivery_watch_state.json").write_text(
            json.dumps({"baseline_established": True}), encoding="utf-8")
        _set_sink([])
        logp = root / "delivery_watch.log"
        before = logp.read_text(encoding="utf-8").count("baseline rebuilt") if logp.is_file() else 0
        r = _run_tick(dry=False)
        after = logp.read_text(encoding="utf-8").count("baseline rebuilt") if logp.is_file() else 0
        check("T", r["sent"] == 0 and len(_sink()) == 0 and (after - before) == 1,
              f"sent={r['sent']} sink={len(_sink())} rebuilt={after - before}（期望 0/0/1）")

        # ---------- A-新（ISS-83 P0-A）：发完首条不留空壳
        # A(t0) 发 1 条；B(t0+1000) 跨出窗外 ⇒ **立即发**。
        # 旧写法用 `setdefault` 预建缓冲壳 ⇒ B 被判窗内、立即 0。
        now = time.time()
        _fresh(root, [])
        _set_sink([])
        st = load_delivery_state()
        st["baseline_established"] = True
        ra = _selftest_rec(999, "cid:a-new-1", now)
        rb = _selftest_rec(999, "cid:a-new-2", now)
        a_new = enqueue_delivery(st, ra, dry=True, now=now)
        no_shell = not (st.get("summaries") or {}).get("owner/neutral_project#999")
        b_new = enqueue_delivery(st, rb, dry=True, now=now + 1000.0)
        check("A-新", a_new == 1 and no_shell and b_new == 1,
              f"A={a_new} no_shell={no_shell} B={b_new}")

        # ---------- F-3：note="" ⇒ sink=0、no_evidence+1（不再 fallback leder:<行号>）
        env = _fresh(root, [])
        _append(Path(env["ledger"]), _worker_row(999, note=""))
        _set_sink([])
        r = _run_tick(dry=False)
        st = load_delivery_state()
        f3 = int((st.get("stats") or {}).get("no_evidence") or 0)
        check("F-3", r["sent"] == 0 and f3 == 1, f"sent={r['sent']} no_evidence={f3}")

        # ---------- F-4：force_replay 两遍 ⇒ 第一遍重放、第二遍 dedup_skips 增
        env = _fresh(root, [])
        led = Path(env["ledger"])
        _append(led, _worker_row(999, note="cid:f4;title:[wk-selftest]-[完工]-[No Notify]-[lwa]"))
        st = load_delivery_state()
        st["baseline_established"] = True
        _set_sink([])
        s1 = scan_deliveries(st, dry=True, now=time.time(), force_replay=True)
        skip1 = int((st.get("stats") or {}).get("dedup_skips") or 0)
        s2 = scan_deliveries(st, dry=True, now=time.time(), force_replay=True)
        skip2 = int((st.get("stats") or {}).get("dedup_skips") or 0)
        check("F-4", s1 == 1 and skip2 > skip1, f"first={s1} skips={skip1}→{skip2}")

        # ---------- F-5：置 baseline_established=False ⇒ seen 键数**不变**（重建只清半行）
        env = _fresh(root, [])
        led = Path(env["ledger"])
        _append(led, _worker_row(999, note="cid:f5-keep;title:[wk-selftest]-[完工]-[No Notify]-[lwa]"))
        st = load_delivery_state()
        st["baseline_established"] = True
        enqueue_delivery(st, _selftest_rec(999, "cid:f5-keep", time.time()), dry=True,
                         now=time.time())
        before_keys = len(st.get("seen") or {})
        st["baseline_established"] = False
        scan_deliveries(st, dry=True, now=time.time())
        after_keys = len(st.get("seen") or {})
        extra("F-5", before_keys == 1 and after_keys == 1,
              f"seen {before_keys}→{after_keys}")

        # ---------- C-1：同单 2 条不同 cid、差 100s ⇒ 1 立即＋1 汇总；flush_at-t0=300
        t0 = datetime(2026, 6, 1, 12, 0, 0).timestamp()
        _fresh(root, [])
        _set_sink([])
        st = load_delivery_state()
        st["baseline_established"] = True
        st["stats"] = {"date": _date_of(t0)}
        c1_a = enqueue_delivery(st, _selftest_rec(999, "cid:c1-a", t0), dry=True, now=t0)
        c1_b = enqueue_delivery(st, _selftest_rec(999, "cid:c1-b", t0), dry=True, now=t0 + 100)
        buf1 = (st.get("summaries") or {}).get("owner/neutral_project#999") or {}
        gap = float(buf1.get("flush_at") or 0) - t0
        middle = len(_sink())
        flush1 = check_pending(st, dry=True, now=t0 + 301)
        extra("C-1", c1_a == 1 and c1_b == 0 and abs(gap - 300.0) < 0.001
              and middle == 1 and flush1["summaries"] == 1 and len(_sink()) == 2,
              f"first={c1_a} second={c1_b} gap={gap:.1f} mid={middle} "
              f"flush={flush1['summaries']} sink={len(_sink())}")

        # ---------- C-2：同 evidence 重扫两遍 ⇒ sink 不增、dedup_skips 增
        t0 = datetime(2026, 6, 1, 12, 0, 0).timestamp()
        _fresh(root, [])
        _set_sink([])
        st = load_delivery_state()
        st["baseline_established"] = True
        st["stats"] = {"date": _date_of(t0)}
        c2_a = enqueue_delivery(st, _selftest_rec(999, "cid:c2", t0), dry=True, now=t0)
        skip_a = int((st.get("stats") or {}).get("dedup_skips") or 0)
        c2_b = enqueue_delivery(st, _selftest_rec(999, "cid:c2", t0), dry=True, now=t0 + 5)
        skip_b = int((st.get("stats") or {}).get("dedup_skips") or 0)
        extra("C-2", c2_a == 1 and c2_b == 0 and len(_sink()) == 1 and skip_b > skip_a,
              f"first={c2_a} replay={c2_b} sink={len(_sink())} skips={skip_a}->{skip_b}")

        # ---------- C-3：同单 N 条不同 cid（N = 阈值+1）⇒ 首条立即、中间入缓冲、
        # 第 N 条熔断。条数按 DELIVERY_MAX_PER_DAY 算，不写死 4——阈值是配置，
        # 写死会让改阈值时这条自测静默失真（ISS-99 把 3 改成 8 时正是如此）。
        t0 = datetime(2026, 6, 1, 12, 0, 0).timestamp()
        _fresh(root, [])
        _set_sink([])
        st = load_delivery_state()
        st["baseline_established"] = True
        st["stats"] = {"date": _date_of(t0)}
        _n3 = DELIVERY_MAX_PER_DAY + 1
        c3 = [enqueue_delivery(st, _selftest_rec(999, f"cid:c3-{i}", t0), dry=True,
                               now=t0 + i * 10) for i in range(_n3)]
        br = (st.get("breakers") or {}).get("owner/neutral_project#999") or {}
        buffered = len(((st.get("summaries") or {}).get("owner/neutral_project#999") or {})
                       .get("items") or [])
        flush3 = check_pending(st, dry=True, now=t0 + 301)
        extra("C-3", c3 == [1] + [0] * (len(c3) - 1) and br.get("count") == _n3
              and buffered == _n3 - 2
              and br.get("enabled") is False and flush3["summaries"] == 1
              and len(_sink()) == 2,
              f"sends={c3} breaker_count={br.get('count')} buffered={buffered} "
              f"sink={len(_sink())}")

        # ---------- C-4：≤50 列全 cid、无「…（共」；>50 列前 50 个＋行区间
        def _mk(n):
            return [{"evidence": f"cid:c4-{i}", "line": i + 1, "ledger_line": i + 1,
                     "repo": "owner/neutral_project", "issue": 999} for i in range(n)]
        text50 = _render_burst("owner/neutral_project#999", _mk(50))
        text51 = _render_burst("owner/neutral_project#999", _mk(51))
        c4_ok = (text50.count("cid:c4-") == 50 and "…（共" not in text50
                 and text51.count("cid:c4-") == 50 and "…（共 51 条" in text51
                 and "第 1-51 行" in text51)
        extra("C-4", c4_ok, f"le50_listed={text50.count('cid:c4-')} "
                            f"le50_more={'…（共' in text50} "
                            f"gt50_listed={text51.count('cid:c4-')} gt50_more={'…（共 51 条' in text51}")

        # ---------- F-1：同单 3 条不同 cid ⇒ PM 收 2 条（1 首单＋1 汇总含 2 cid）
        t0 = datetime(2026, 6, 1, 12, 0, 0).timestamp()
        _fresh(root, [])
        _set_sink([])
        st = load_delivery_state()
        st["baseline_established"] = True
        st["stats"] = {"date": _date_of(t0)}
        f1 = [enqueue_delivery(st, _selftest_rec(999, f"cid:f1-{i}", t0), dry=True,
                               now=t0 + i * 10) for i in range(3)]
        f1_flush = check_pending(st, dry=True, now=t0 + 301)
        f1_texts = [r.get("text") or "" for r in _sink()]
        extra("F-1", f1 == [1, 0, 0] and f1_flush["summaries"] == 1 and len(f1_texts) == 2
              and sum(t.count("cid:f1-") for t in f1_texts) == 3,
              f"sends={f1} flush={f1_flush['summaries']} sink={len(f1_texts)}")

        # ---------- F-2（P2-1 改写）：3 行里 1 条带标记、1 条不带、1 条空 note
        # 与 F-1 的输入**不同**：这里走真实台账（`scan_deliveries`），标记只出现在
        # 正文里、不参与任何判定；空 note 的行按 E-2b 不投递，只记 `no_evidence`。
        t0 = datetime(2026, 6, 1, 12, 0, 0).timestamp()
        env = _fresh(root, [])
        led = Path(env["ledger"])
        _append(led, _worker_row(999, note="cid:f2-mark [WK:wk-selftest-mark];title:[wk-selftest]-[完工]-[No Notify]-[lwa]"))
        _append(led, _worker_row(999, note="cid:f2-plain;title:[wk-selftest]-[完工]-[No Notify]-[lwa]"))
        _append(led, _worker_row(999, note=""))
        _set_sink([])
        st = load_delivery_state()
        st["baseline_established"] = True
        st["offset"] = 0
        st["stats"] = {"date": _date_of(t0)}
        f2_sent = scan_deliveries(st, dry=True, now=t0)
        f2_flush = check_pending(st, dry=True, now=t0 + 301)
        f2_texts = [r.get("text") or "" for r in _sink()]
        f2_noev = int((st.get("stats") or {}).get("no_evidence") or 0)
        extra("F-2", f2_sent == 1 and f2_flush["summaries"] == 1 and len(f2_texts) == 2
              and f2_noev == 1,
              f"sent={f2_sent} flush={f2_flush['summaries']} sink={len(f2_texts)} "
              f"no_evidence={f2_noev}")

        # ---------- B-新：23:59:30 入缓冲；00:00:10 日切 ⇒ 日切 tick 发 1 条
        day1 = datetime(2026, 11, 17, 23, 59, 30).timestamp()
        day2 = day1 + 40.0
        _fresh(root, [])
        _set_sink([])
        st = load_delivery_state()
        st["baseline_established"] = True
        st["stats"] = {"date": _date_of(day1)}
        first_b = enqueue_delivery(st, _selftest_rec(999, "cid:early", day1), dry=True, now=day1)
        second_b = enqueue_delivery(st, _selftest_rec(999, "cid:late", day1), dry=True,
                                    now=day1 + 1)
        _set_sink([])
        stats_roll(st, day2, dry=True)
        b_new_texts = [r.get("text") or "" for r in _sink()]
        b_new_ok = (first_b == 1 and second_b == 0 and len(b_new_texts) == 1
                    and "cid:late" in b_new_texts[0] and not (st.get("summaries") or {}))
        check("B-新", b_new_ok, f"first={first_b} second={second_b} "
                                f"sink={len(b_new_texts)} summaries={len(st.get('summaries') or {})}")

        # ---------- U-新：本 tick 入队 1 条 undelivered ⇒ 本轮 retried=0 且 offset 不越该行
        _fresh(root, [])
        st = load_delivery_state()
        st["baseline_established"] = True
        st["_tick_started"] = 5000.0
        _append_undelivered(st, _selftest_rec(999, "cid:u-new", 5000.0), 5000.0)
        off_before = int(st.get("undelivered_offset") or 0)
        r1 = retry_undelivered(st, dry=True, now=5000.0)
        off_mid = int(st.get("undelivered_offset") or 0)
        _set_sink([])
        st["_tick_started"] = 5100.0                   # 下一轮 tick
        r2 = retry_undelivered(st, dry=True, now=5100.0)
        u_ok = (r1 == 0 and off_mid == off_before and r2 == 1)
        check("U-新", u_ok, f"first={r1} offset {off_before}→{off_mid} next={r2}")

        # ---------- X-新：日切 flush 抛异常 ⇒ 熔断已解、缓冲保留、save 仍执行
        day1 = datetime(2026, 11, 17, 23, 59, 0).timestamp()
        day2 = day1 + 120.0
        _fresh(root, [])
        st = load_delivery_state()
        st["baseline_established"] = True
        st["stats"] = {"date": _date_of(day1)}
        st["breakers"] = {"owner/neutral_project#999":
                          {"date": _date_of(day1), "count": 4, "enabled": False}}
        st["summaries"] = {"owner/neutral_project#999":
                           {"flush_at": day1 + 300, "date": _date_of(day1),
                            "items": [{"evidence": "cid:x-new", "line": 1,
                                       "worker": "w", "repo": "owner/neutral_project",
                                       "issue": 999, "ledger_line": 1,
                                       "detected_ts": day1}]}}

        def _boom(*a, **kw):
            raise RuntimeError("sink down")
        stats_roll(st, day2, dry=True, flush=_boom)
        x_ok = (st.get("breakers") == {}
                and "owner/neutral_project#999" in (st.get("summaries") or {}))
        check("X-新", x_ok, f"breakers={st.get('breakers')} "
                            f"kept={'owner/neutral_project#999' in (st.get('summaries') or {})}")

        # ---------- Y-新：23:59:30 发首条；00:00:10 到第 2 条 ⇒ 立即发（不当窗内）
        day1 = datetime(2026, 11, 17, 23, 59, 30).timestamp()
        day2 = day1 + 40.0
        _fresh(root, [])
        _set_sink([])
        st = load_delivery_state()
        st["baseline_established"] = True
        st["stats"] = {"date": _date_of(day1)}
        y1 = enqueue_delivery(st, _selftest_rec(999, "cid:y1", day1), dry=True, now=day1)
        after_y1 = len(_sink())
        stats_roll(st, day2, dry=True)                 # 日切：锚点仍在，但日期变了
        y_texts = len(_sink()) - after_y1         # 日切不应有新增（缓冲是空的）
        y2 = enqueue_delivery(st, _selftest_rec(999, "cid:y2", day2), dry=True, now=day2)
        y_ok = (y1 == 1 and y_texts == 0 and y2 == 1
                and bool(st.get("last_nudge")))
        check("Y-新", y_ok, f"first={y1} flush={y_texts} second={y2} "
                            f"last_nudge={'保留' if st.get('last_nudge') else '空'}")

        # ---------- FS（ISS-83 P0-1）：唯一的强制开关是三处抑制全跳过
        # 窗内（首条 +5s）给 `breaker_off=True` ⇒ 立即发；不给 ⇒ 并入汇总。
        # 旧写法只在前两处有旁路，第三处 `_window_open` 没有 ⇒ 窗内
        # 新 cid 被并进汇总（生产实测：13:47:13 与 13:47:30 相隔 17 秒两次熔断放行，
        # 旧代码两次都紧跟一条【收单】，新代码只发出一条）。
        t0 = datetime(2026, 6, 1, 12, 0, 0).timestamp()
        _fresh(root, [])
        _set_sink([])
        st = load_delivery_state()
        st["baseline_established"] = True
        st["stats"] = {"date": _date_of(t0)}
        fs_1 = _ENQUEUE_IMPL(st, _selftest_rec(999, "cid:fs-1", t0), dry=True, now=t0)
        fs_2 = _ENQUEUE_IMPL(st, _selftest_rec(999, "cid:fs-2", t0), dry=True, now=t0 + 5)
        merged_2 = int((st.get("stats") or {}).get("merged") or 0)
        fs_3 = _ENQUEUE_IMPL(st, _selftest_rec(999, "cid:fs-3", t0), dry=True,
                                now=t0 + 6, breaker_off=True)
        merged_3 = int((st.get("stats") or {}).get("merged") or 0)
        fs_4 = _ENQUEUE_IMPL(st, _selftest_rec(999, "cid:fs-4", t0), dry=True,
                                now=t0 + 7, breaker_off=True)
        check("FS", fs_1 == 1 and fs_2 == 0 and merged_2 == 1 and fs_3 == 1
              and merged_3 == 1 and fs_4 == 1,
              f"first={fs_1} window={fs_2}(merged={merged_2}) "
              f"force={fs_3}(merged={merged_3}) again={fs_4}")

        # ---------- FS-BR（QA 原靶）：3 发 → 熔断 → 21 秒后新 cid，给了强制开关 ⇒ 发 1 条
        # 两个 cid 必须不同：同一 evidence 会先被精确键去重（返回 0 且不记 `dedup_skips`），
        # 那样「plain=0」证明的是去重而不是熔断，判据就废了。
        # 同时钉住「force 不污染熔断态」：熔断记录原样保留（date/count/enabled 不变），
        # 不给 force 的新 cid 仍被判 0 ⇒ 闸确实还在读，不是被 force 关掉。
        t0 = datetime(2026, 6, 1, 12, 0, 0).timestamp()
        _fresh(root, [])
        _set_sink([])
        st = load_delivery_state()
        st["baseline_established"] = True
        st["stats"] = {"date": _date_of(t0)}
        for i in range(DELIVERY_MAX_PER_DAY + 1):
            _ENQUEUE_IMPL(st, _selftest_rec(999, f"cid:fsbr-{i}", t0), dry=True,
                             now=t0 + i * 10)
        key = "owner/neutral_project#999"
        br_before = dict((st.get("breakers") or {}).get(key) or {})
        plain = _ENQUEUE_IMPL(st, _selftest_rec(999, "cid:fsbr-plain", t0), dry=True,
                                 now=t0 + 21)
        br_after_plain = dict((st.get("breakers") or {}).get(key) or {})
        forced = _ENQUEUE_IMPL(st, _selftest_rec(999, "cid:fsbr-forced", t0), dry=True,
                                  now=t0 + 21, breaker_off=True)
        br_after_force = dict((st.get("breakers") or {}).get(key) or {})
        check("FS-BR", br_before.get("enabled") is False and plain == 0 and forced == 1
              and br_after_plain == br_before and br_after_force == br_before,
              f"breaker_enabled={br_before.get('enabled')} plain={plain} forced={forced} "
              f"br 保持={br_after_force == br_before}")

        # ---------- P7（ISS-83 P1-1）：`_prune_pending` 补 7 天判据
        # 12 条 30 天前的 escalated 必须全清；未 escalated 的 30 天条目必须保留
        # （升级判定的输入，丢了等于放弃告警）；`MAX=200` 只在 escalated 内淘汰。
        now = time.time()
        st = {"pending": {}}
        for i in range(12):
            st["pending"][f"dl-old-{i}"] = {"repo": "owner/neutral_project", "issue": 999,
                                            "evidence": f"cid:old-{i}", "nudge_ts":
                                            now - 30 * 86400, "escalated": True}
        for i in range(2):
            st["pending"][f"dl-oldun-{i}"] = {"repo": "owner/neutral_project", "issue": 999,
                                              "evidence": f"cid:oldun-{i}", "nudge_ts":
                                              now - 30 * 86400, "escalated": False}
        for i in range(3):
            st["pending"][f"dl-fresh-{i}"] = {"repo": "owner/neutral_project", "issue": 999,
                                              "evidence": f"cid:fresh-{i}", "nudge_ts":
                                              now - 60, "escalated": True}
        _prune_pending(st, now)
        left = set(st["pending"])
        old_gone = not any(k.startswith("dl-old-") for k in left)
        un_kept = all(f"dl-oldun-{i}" in left for i in range(2))
        fresh_kept = all(f"dl-fresh-{i}" in left for i in range(3))

        # MAX 仍只在 escalated 集合内按最旧淘汰（201 条 ⇒ 留 200）
        st2 = {"pending": {f"dl-cap-{i}": {"nudge_ts": now - i, "escalated": True}
                           for i in range(201)}}
        _prune_pending(st2, now)
        cap_kept = len(st2["pending"]) == DELIVERY_PENDING_MAX

        # 生产路径：`check_pending` 把 `now` 传下来，老条目在同一轮被清掉
        st3 = {"pending": {"dl-path": {"repo": "owner/neutral_project", "issue": 999,
                                       "project": "neutral_project",
                                       "evidence": "cid:path", "nudge_ts": now - 30 * 86400,
                                       "escalated": True}},
               "summaries": {}, "stats": {"date": _date_of(now)}}
        _set_sink([])
        check_pending(st3, dry=True, now=now)
        path_pruned = not st3["pending"]
        check("P7", old_gone and un_kept and fresh_kept and cap_kept and path_pruned,
              f"old_gone={old_gone} un_kept={un_kept} fresh_kept={fresh_kept} "
              f"cap={len(st2['pending'])} path_pruned={path_pruned}")

        # ---------- 回归 8：单条交付立刻 sink=1，正文是【收单】
        env = _fresh(root, [])
        _append(Path(env["ledger"]), _worker_row(999, note="cid:reg-8;title:[wk-selftest]-[完工]-[No Notify]-[lwa]"))
        _set_sink([])
        r = _run_tick(dry=False)
        reg_texts = [r.get("text") or "" for r in _sink()]
        extra("回归 8", r["sent"] == 1 and len(reg_texts) == 1
              and reg_texts[0].startswith("【收单】"),
              f"sent={r['sent']} text={reg_texts[0][:12] if reg_texts else '无'}")

        # ---------- 红线断言：三道闸真能被读到（U1 的反向断言）
        # 这一步**必须**放在最后，且必须能在闸缺失时变红。
        os.environ["DELIVERY_FIXTURE"] = "1"
        os.environ["DELIVERY_SEND_SINK"] = str(root / "gate_probe.jsonl")
        os.environ["DELIVERY_ALLOW_SEND"] = "1"
        try:
            gates_read = (gate_fixture() and gate_sink() and gate_allow_send())
            err_with_sink = gate_check()               # 有 sink ⇒ 应无错
        finally:
            for k in ("DELIVERY_FIXTURE", "DELIVERY_SEND_SINK", "DELIVERY_ALLOW_SEND"):
                os.environ.pop(k, None)
        gates_default = (not gate_fixture() and not gate_sink() and not gate_allow_send())
        check("GATE", gates_read and not err_with_sink and gates_default,
              f"读到={gates_read} 有sink时无错={not err_with_sink} 默认全关={gates_default}")

        # ---------- SM（issue #18 本体）：--send-mode 三态 ＋ 只读 ＋ 退出码
        for k in ("DELIVERY_FIXTURE", "DELIVERY_SEND_SINK", "DELIVERY_ALLOW_SEND"):
            os.environ.pop(k, None)
        m_real, _w, rc_real = send_mode(False)
        os.environ["DELIVERY_FIXTURE"] = "1"
        os.environ["DELIVERY_SEND_SINK"] = str(root / "sm.jsonl")
        m_fix, _w2, rc_fix = send_mode(False)
        for k in ("DELIVERY_FIXTURE", "DELIVERY_SEND_SINK"):
            os.environ.pop(k, None)
        os.environ["DELIVERY_SEND_SINK"] = str(root / "sm2.jsonl")
        m_dry, _w3, rc_dry = send_mode(False)
        os.environ.pop("DELIVERY_SEND_SINK", None)
        m_dryflag, _w4, _rc4 = send_mode(True)
        # 只读性：调用 --send-mode 不得产生任何 state 文件写入
        before = {p.name: p.stat().st_mtime_ns for p in root.glob("*.json*") if p.is_file()}
        print_send_mode(False)
        after = {p.name: p.stat().st_mtime_ns for p in root.glob("*.json*") if p.is_file()}
        check("SM", (m_real == "real" and m_fix == "fixture" and m_dry == "dry"
                     and m_dryflag == "dry" and rc_real == rc_fix == rc_dry == 0
                     and before == after),
              f"real={m_real} fixture={m_fix} dry={m_dry} dryflag={m_dryflag} 只读={before == after}")

    except Exception as exc:  # noqa: BLE001
        delivery_log(f"自检异常：{type(exc).__name__}: {exc}")
        results.append(("EXC", False, f"{type(exc).__name__}: {exc}"))
    finally:
        _set_sink(saved_sink)
        configure(saved_config)
        os.environ.pop("DELIVERY_NO_INJECT", None)

    passed = sum(1 for _t, ok, _d in results if ok)
    total = 33          # A–T ＋ V（#92 去重键）＋ GATE ＋ SM（#18 --send-mode）
                        # ＋ ISS-83 新增 7：A-新／B-新／U-新／X-新／Y-新／F-3(no_evidence)／F-4(force_replay)
                        # ＋ ISS-83 退修 3：FS(force_send 唯一发出口)／FS-BR(QA 原靶时序)／P7(pending 7 天判据)
    for tag, ok, detail in results:
        print(f"[self-test] {tag} {'通过' if ok else '失败'}" + (f"（{detail}）" if detail else ""))
    for tag, ok, detail in extras:
        print(f"[verify] {tag} {'通过' if ok else '失败'}" + (f"（{detail}）" if detail else ""))
    elapsed = time.time() - started
    print(f"--self-test: A–T＋V＋SM {passed}/{total} 通过 · 耗时 {elapsed:.1f}s")
    if elapsed > 30:
        print("[self-test] 超时（预算 30s）", file=sys.stderr)
        return EXIT_SELFTEST_FAILED
    if any(not ok for _t, ok, _d in extras):
        return EXIT_SELFTEST_FAILED
    return 0 if passed == total else EXIT_SELFTEST_FAILED
