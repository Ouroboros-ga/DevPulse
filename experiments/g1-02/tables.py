"""Produce a public aggregate appendix without including any private identifiers."""
import json
from pathlib import Path
import sys

MODES = ["poll1000", "poll100", "poll25", "watch100", "watch25", "lite100", "lite25",
         "lite10", "timer10", "timer5", "etw", "etw100", "mix",
         "etwWide", "etwWide100", "mixWide", "kernel100"]
CHECK_MODES = ["etwCommon", "etwCommon64", "etwProbe", *MODES]
SCENARIOS = {"preexisting": "先有服务", "check": "诊断目标", "mixed": "错峰创建", "long": "长任务",
             "restart": "快速重启", "cluster": "集中创建", "concurrent": "同名并发",
             "inside_pause": "完全在暂停内", "lost_in_pause": "暂停内退出",
             "born_in_pause": "暂停内启动", "outlives": "观察后退出", "after_resume": "恢复后启动"}
BUCKETS = {"<10": "不足 10 ms", "10-100": "10–100 ms", "100-1000": "100 ms–1 s",
           "1000-10000": "1–10 s", "10000+": "≥10 s"}


def rate(a, b):
    return f"{a}/{b} ({a/b:.1%})" if b else "—"


def latency(x):
    return f"{x:.2f}" if x is not None else "—"


def cost_tables(costs):
    modes = ["baseline-main", *MODES[:5], "baseline-lite", *MODES[5:8],
             "baseline-timer", *MODES[8:]]
    out = [
        "", "## 同计划的开销", "",
        "各轮取中位数。Δ 先减去同种子的对应基线，再取中位数。CPU 与用时均为毫秒，写入为 KiB。"
        "lite 档与 baseline-lite 配对，timer 档与 baseline-timer 配对。全量表、事件和混合档与 baseline-main 配对。"
        "整组 CPU 和写入含候选。为避免混加不同时间点的峰值，控制器及目标的工作集和候选工作集分表列出。"
        "工作集为采样中位数 / 采样最大值，单位 MiB。握手为进程创建请求到收到首次正确应答的 P50 / P95，"
        "每轮 47 例，不含观察前启动的服务。延长指原始句柄仍未退出而额外等待的轮数。",
        "",
        "| 路线 | 轮 | 整组 CPU | Δ CPU | 控制器及目标工作集 | 整组写入 | Δ 写入 | 用时 | Δ 用时 | 握手 | 延长 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]

    def pair(a, b, scale=1):
        return f"{a/scale:.2f} / {b/scale:.2f}" if a is not None and b is not None else "—"

    for name in modes:
        if name not in costs:
            continue
        c = costs[name]
        def change(key, scale=1):
            return f"{c[key]/scale:+.2f}" if key in c else "—"

        out.append(f"| {name} | {c['rounds']} | {c['cpu_ms']:.2f} | {change('cpu_delta_ms')} | "
                   f"{pair(c['group_rss'], c['group_peak'], 2**20)} | {c['write_bytes']/1024:.2f} | "
                   f"{change('write_delta', 1024)} | {c['elapsed_ms']:.2f} | {change('wall_delta_ms')} | "
                   f"{pair(c['launch_p50_ms'], c['launch_p95_ms'])} | {c['extensions']} |")
    out.extend([
        "", "## 单独的观察器", "",
        "占比按逻辑处理器总量归一。采样间隔取同一实例相邻快照的均值 / P95。就绪耗时从启动或发送工作指令开始，"
        "增强模式不含人工授权。查询耗时含一次独立解释器冷启动，未计入上表。"
        "ETW 缓冲为开启时实际分配的容量，另列于进程工作集之外。", "",
        "| 路线 | CPU ms | 占比 | 工作集 MiB | 写入 KiB | 采样间隔 ms | 就绪 ms | 查询 ms | ETW 缓冲 KiB |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for name in MODES:
        if name not in costs:
            continue
        c = costs[name]
        step = pair(c.get('interval_mean_ms'), c.get('interval_p95_ms'))
        out.append(f"| {name} | {c['candidate_cpu']:.2f} | {c['cpu_percent']:.3f}% | "
                   f"{pair(c['rss_bytes'], c['peak_bytes'], 2**20)} | {c['candidate_write']/1024:.2f} | "
                   f"{step} | {c['ready_ms']:.2f} | {c['query_ms']:.2f} | {c['trace_pool_kib']:.0f} |")
    return out


def last_table(latest):
    if not latest:
        return []
    lines = ["", "## 末次观测与实际退出", "",
             "主试验含先存服务。分母只计已核准创建身份且有快照或启动事件的实例，排除单独的停止记录。"
             "迟到指接收时刻不早于原始句柄的退出时间。时差仅取迟到的末次观测，单位 ms。"
             "最后一列指接收末次正向记录时已收到退出证据的例数。没有正向记录时不报比例。", "",
             "| 路线 | 有正向记录 | 首次迟到 | 末次迟到 | 时差 P50 / P95 / 最大 | 已获退出证据 |",
             "| --- | ---: | ---: | ---: | ---: | ---: |"]
    for mode in MODES:
        if mode in latest:
            d = latest[mode]
            lag = " / ".join(latency(d[k]) for k in ("p50", "p95", "max")) if d["last_late"] else "—"
            lines.append(f"| {mode} | {d['observed']} | {d['first_late']} | "
                         f"{rate(d['last_late'], d['observed'])} | {lag} | {d['already_exited']} |")
    return lines


def trace_tables(data):
    if not data.get("traces"):
        return []
    lines = [
        "", "## ETW 会话与目标记录", "",
        "各轮相加。自测列为收到 / 成功写入 / 尝试的无载荷标记。全部回调包含自测和非目标活动。"
        "提供程序列只计本次所选进程提供程序，进程事件列进一步只计启动及停止类型，均在映像筛选前。"
        "目标列只计匹配本轮随机映像且不在暂停内的原生通知，不含快照和句柄。"
        "丢事件和丢实时缓冲为会话计数，解码错误也可能来自非目标。横杠表示没有此项测量。", "",
        "| 窗口 | 路线 | 轮 | 自测 | 全部回调 | 提供程序 | 进程事件 | 目标启 / 停 | 丢事件 | 丢实时缓冲 | 解码错误 |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for case, label in (("check", "诊断"), ("matrix", "主表"), ("gap", "暂停")):
        entries = data["traces"].get(case, {})
        for name in CHECK_MODES:
            if name not in entries:
                continue
            item = entries[name]
            marker = "—"
            if item["marker_attempts"]:
                marker = f"{item['markers']} / {item['marker_ok']} / {item['marker_attempts']}"
            values = [label, name, item["rounds"], marker, item["callbacks"], item["provider_records"],
                      item["delivered"], f"{item['starts']} / {item['stops']}", item["lost"],
                      item["buffers_lost"], item["decode_errors"]]
            lines.append("| " + " | ".join("—" if val is None else str(val) for val in values) + " |")
    return lines


def notification_tables(notifications):
    if not notifications:
        return []
    lines = ["", "## 系统进程通知的独立核对", "",
             "kernel100 没有导出可核实的进程创建 FILETIME。仅在独立真值中本轮 PID 唯一、同类通知唯一、"
             "事件时间和退出状态符合控制器记录时，才把通知计入本表。不能计入上面的身份或退出确认。"
             "到达延迟从真实创建或退出起算，单位 ms，列 P50 / P95。迟到指启动通知到达时实例已经退出。"
             "分桶排除先存服务。按场景保留全部真值，含暂停和窗口外端点。", ""]
    for case, title in (("check", "诊断"), ("matrix", "主表"), ("gap", "暂停")):
        part = notifications.get(case, {}).get("kernel100")
        if not part:
            continue
        c = part["counts"]
        lines.extend([f"**{title}** 接收 {c['received']} 条，未通过关系与时间核对 {c['rejected']} 条，"
                      f"涉及同 PID 多代的通知 {c['ambiguous']} 条，多余重复 {c['repeated']} 条。", "",
                      "| 分组 | 真值 | 启动通知 | 停止通知 | 启动到达 | 停止到达 | 迟到 |",
                      "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"])
        entries = [("全部", part["total"])]
        if case == "matrix":
            entries.append(("窗口内启动", part["after_open"]))
            entries.extend((label, part["buckets"][b]) for b, label in BUCKETS.items())
        entries.extend((label, part["scenarios"][s]) for s, label in SCENARIOS.items()
                       if s in part["scenarios"])
        for label, m in entries:
            n = m["n"]
            delay = [" / ".join(latency(m[key + suffix]) for suffix in ("_p50", "_p95"))
                     for key in ("start", "stop")]
            row = [label, str(n), rate(m["start"], n), rate(m["stop"], n), *delay, str(m["late"])]
            lines.append("| " + " | ".join(row) + " |")
        lines.append("")
        if case == "matrix":
            stats = part["after_open"]
            lines.extend(["仅比较窗口内新实例的可核对通知。偏移为事件时间戳减原始句柄时间，单位 ms。"
                          "完全一致按 100 ns 原值比较，时差只在展示时四舍五入。", "",
                          "| 事件 | 时间戳完全一致 | 偏移 P50 | 偏移 P95 |",
                          "| --- | ---: | ---: | ---: |"])
            for kind, label in (("start", "启动"), ("stop", "停止")):
                offsets = [stats.get(kind + "_offset_" + q) for q in ("p50", "p95")]
                matches = rate(stats[kind + "_exact"], stats[kind]) if offsets[0] is not None else "—"
                values = ["—" if x is None else f"{x:+.4f}" for x in offsets]
                lines.append("| " + " | ".join([label, matches, *values]) + " |")
            lines.append("")
    return lines[:-1]


def render(data):
    output = [
        "# G1-02 · 分桶与分场景复算",
        "",
        "由 `tables.py` 从已复算批次生成。[方法与口径](README.md) · [结论](RESULTS.md)",
        "",
        "每例是一份独立启动真值。启动指有快照或启动事件证据，退出需时间和状态码吻合。"
        "仅收到带创建时间的停止事件可以确认身份及退出，启动仍记作漏采。原生启动事件数另列。"
        "发现时间取收到首条启动或快照证据的时刻，迟到指发现时已经退出。"
        "延迟均为毫秒，按中位数 / P95 列出。横杠表示没有分母或没有相应的延迟样本。",
        "",
        "桶按实测寿命左闭右开。分桶表排除观测前已存在的服务，按场景表另列该服务。"
        "暂停表保留整个真值集，暂停内的缺失属于已知空档。观察结束后才退出时不得补记。",
        "",
        "正确率为正确确认 / 全部确认，覆盖率为全部确认 / 有效真值，误关联率为错误确认 / 有效真值。"
        "末列依次列候选、未知、整例漏采、无真值、不适用。重复表示同一真值多出的实例行数。"
        "仅缺一端的实例仍可确认身份。",
    ]
    for family, view, title, labels in (
            ("matrix", "buckets", "连续观测中启动的实例", BUCKETS),
            ("matrix", "scenarios", "完整窗口的各类任务", SCENARIOS),
            ("gap", "scenarios", "暂停与恢复", SCENARIOS),
            ("check", "scenarios", "独立诊断窗口", SCENARIOS)):
        if not data.get(family):
            continue
        output.extend(["", "## " + title, "",
                       "| 路线 | 分组 | 真值 | 启动 | 退出 | 启动事件 | 迟到 | 发现延迟 | 退出延迟 | 重复 | 正确率 | 覆盖率 | 误关联率 | 候 / 未 / 漏 / 无 / 不适用 |",
                       "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"])
        for mode in CHECK_MODES if family == "check" else MODES:
            if mode not in data[family]:
                continue
            part = data[family][mode]
            rows = part[view]
            total = part["after_open" if view == "buckets" else "total"]
            for label, m in [("合计", total)] + [(label, rows[key]) for key, label in labels.items()
                                                 if key in rows]:
                n = int(m["n"])
                d = " / ".join(latency(m[key]) for key in ("p50", "p95"))
                e = " / ".join(latency(m[key]) for key in ("exit_p50", "exit_p95"))
                other = " / ".join(str(int(m[key])) for key in
                                   ("candidate", "unknown", "missing", "no_truth", "not_applicable"))
                cells = [mode, label, str(n), rate(m["start"], n), rate(m["exit"], n),
                         str(int(m["events"])), str(int(m["late"])), d, e, str(int(m["duplicates"])),
                         rate(m["correct"], m["confirmed"]), rate(m["confirmed"], n),
                         rate(m["wrong"], n), other]
                output.append("| " + " | ".join(cells) + " |")
    output.extend(last_table(data.get("last", {})))
    output.extend(trace_tables(data))
    output.extend(notification_tables(data.get("notifications", {})))
    output.extend(cost_tables(data["costs"]))
    return "\n".join(output) + "\n"


if __name__ == "__main__":
    sys.stdout.buffer.write(render(json.loads(Path(sys.argv[1]).read_bytes())).encode("utf-8"))
