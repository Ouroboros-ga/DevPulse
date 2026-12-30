"""Render only known labels and numeric summaries from a verified hybrid audit."""
import sys

from audit import EVIDENCE, read, verify_files
from hybrid_review import MIX
from tables import BUCKETS, SCENARIOS, latency, rate

ORDER = ("timer10", *MIX, "timer5")
LABELS = dict(SCENARIOS, immediate="立即 EOF", brief="短暂等待后 EOF")
CASES = dict(matrix="常规", boundary="短进程", gap="暂停和恢复")


def capture(r):
    n = r["n"]
    return [n, rate(r["start"], n), rate(r["exit"], n),
            f'{latency(r["p50"])} / {latency(r["p95"])}',
            f'{latency(r["exit_p50"])} / {latency(r["exit_p95"])}',
            rate(r["correct"], r["confirmed"]), rate(r["confirmed"], n), rate(r["wrong"], n),
            f'{r["unknown"]} / {r["missing"]}', f'{r["candidate"]} / {r["no_truth"]} / {r["not_applicable"]}',
            r["duplicates"], r["late"], r["within10_live"]]


def hints(r):
    return [r["n"], r["notice"], r["notice_exit"], r["seen_either"],
            f'{r["extra"]} / {r["extra_pair"]} / {r["extra_live"]}',
            r["earlier"], r["notice_late"],
            f'{latency(r["notice_p50"])} / {latency(r["notice_p95"])}',
            f'{latency(r["notice_exit_p50"])} / {latency(r["notice_exit_p95"])}',
            f'{latency(r["extra_p50"])} / {latency(r["extra_p95"])}',
            r["stamp_equal"], latency(r["offset_p50"] * 1000 if r["notice"] else None)]


def table(out, labels, rows):
    out.extend(["", "| " + " | ".join(labels) + " |", "| --- " + "| ---: " * (len(labels)-1) + "|"])
    for row in rows:
        if len(row) != len(labels):
            raise ValueError("mismatched public columns")
        out.append("| " + " | ".join(map(str, row)) + " |")


def pair(x, y, scale=1):
    return f"{x/scale:.2f} / {y/scale:.2f}"


def resource(out, group):
    out.extend(["", "### 每轮成本中位数", "",
                "CPU、耗时、握手和查询用 ms，工作集用 MiB，写入用 KiB。Δ 按同种子逐轮减去空白基线后取中位数。",
                "整组 CPU 和写入包含观察器。控制器与目标合计工作集和观察器工作集分别列采样中位数 / 最大值。",
                "握手为请求创建至首次正确应答，排除先存。就绪含观察器准备，复用辅助进程的组不含 UAC。"])
    rows, observers, changes = [], [], []
    for mode in ("baseline", *ORDER):
        c = group[mode]["cost"]
        rows.append([mode, c["rounds"], latency(c["elapsed_ms"]), latency(c["cpu_ms"]),
                     latency(c.get("cpu_delta_ms")), latency(c["write_bytes"]/1024),
                     latency(c["write_delta"]/1024) if mode != "baseline" else "—",
                     pair(c["group_rss"], c["group_peak"], 2**20),
                     pair(c["launch_p50_ms"], c["launch_p95_ms"])])
        if mode == "baseline":
            continue
        observers.append([mode, latency(c["candidate_cpu"]), f'{c["cpu_percent"]:.4f}%',
                          pair(c["rss_bytes"], c["peak_bytes"], 2**20),
                          latency(c["trace_pool_kib"]/1024), latency(c["candidate_write"]/1024),
                          pair(c["ready_ms"], c["query_ms"])])
        if mode == "timer10":
            continue
        diff = group[mode]["vs10"]

        def delta(key, scale=1):
            d = diff[key]
            return f'{d["mid"]/scale:+.2f} [{d["low"]/scale:+.2f}, {d["high"]/scale:+.2f}]'

        changes.append([mode, delta("observer_cpu_ms"), delta("observer_rss_bytes", 2**20),
                        delta("observer_write_bytes", 1024), delta("cpu_ms"), delta("write_bytes", 1024)])
    table(out, "路线 轮次 耗时 整组CPU ΔCPU 整组写入 Δ写入 控制器和目标工作集 握手P50/P95".split(), rows)
    table(out, "观察器 CPU 整机占比 工作集 内核缓冲MiB 写入 就绪/离线查询".split(), observers)
    out.extend(["", "相对 timer10 的同种子差值，依次为中位数和 [最小值, 最大值]。"])
    table(out, "路线 观察器CPU 工作集 写入 整组CPU 整组写入".split(), changes)


def render(result):
    out = ["# G1-02 系统 ETW 混合补测明细", "",
           "[结论与边界](HYBRID.md) · 分桶按控制器实测寿命，左闭右开。总计与分桶排除先存，场景表另列先存。",
           "启动指核准身份并有首次观测，退出需核对时间和状态码。发现和退出延迟按命中端点列 P50 / P95，单位 ms。",
           "正确率分母为全部确认。覆盖率和误关联率分母为真值数。横杠表示无真值、无确认或无命中端点。",
           "晚发现指首次快照不早于真实退出。末列为创建起 10 ms 内且早于退出时发现的数量。",
           "暂停内和窗外端点仍保留在诊断表，没有为缺口补值。先存按实际创建起算，包含观察前的等待。"]
    header = "路线 分组 真值 启动 退出 发现延迟 退出延迟 正确率 覆盖率 误关联率 未知/漏采 候选/无真值/不适用 重复 晚发现 10ms内且存活".split()
    for key, title in CASES.items():
        group = result["cases"][key]
        out.extend(["", "## " + title])
        if key != "gap":
            table(out, header, ([m, "合计", *capture(group[m]["total"])] for m in ORDER))
            table(out, header, ([m, label, *capture(group[m]["buckets"][b])]
                                for b, label in BUCKETS.items() for m in ORDER))
        table(out, header, ([m, LABELS[s], *capture(group[m]["scenarios"][s])]
                            for s in group["timer10"]["scenarios"] for m in ORDER))
        if key == "gap":
            continue
        out.extend(["", "### 事后可以核对的系统通知", "",
                    "任一路为有首次快照或可核对启动通知的真值数。新增仅指同一窗口首次快照没找到的启动线索，"
                    "双端和仍在运行均为新增的子集。抢先指通知早于首次快照。晚到指启动通知不早于实际退出。",
                    "通知延迟为实际交付相对对应真值端点的 P50 / P95，单位 ms。同刻指事件时间戳等于创建时间。"])
        hints_rows = []
        for b, label in [(None, "合计"), *BUCKETS.items()]:
            for m in MIX:
                r = group[m]["buckets"][b] if b else group[m]["total"]
                if r["n"]:
                    hints_rows.append([m, label, *hints(r)])
        table(out, "路线 寿命 真值 启 停 任一路 新增/双端/仍在运行 抢先 晚到 启延迟 停延迟 新增延迟 同刻 时戳偏移中位µs".split(), hints_rows)
        out.extend(["", "各轮按配对顺序列出。每项依次为启动命中 / 真值 / 仅新增线索。"])
        def per_seed(r):
            return f'{r["start"]}/{r["n"]}/{r["extra"]}'
        table(out, ["路线", "全组逐轮", "不足 10 ms 逐轮"],
              ([m, *[" · ".join(per_seed(a[b]) for a in group[m]["rounds"]) for b in ("total", "short")]]
               for m in ORDER))
        resource(out, group)
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    name, = sys.argv[1:]
    verify_files(name)
    sys.stdout.buffer.write(render(read(EVIDENCE / name)).encode("utf-8"))
