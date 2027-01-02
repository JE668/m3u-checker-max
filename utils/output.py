import json
import os
import tempfile
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from utils.config import (
    ADULT_M3U,
    ADULT_TXT,
    LOG_FILE,
    M3U_HEADER,
    MIN_RESOLUTION,
    MIN_RESOLUTION_PIXELS,
    OUTPUT_M3U,
    OUTPUT_STATS,
    OUTPUT_TXT,
    RESOLUTION_STRICT,
    SUCCESS_LOG_SAMPLE_LIMIT,
    live_print,
)
from utils.loaders import get_local_logo_url


__all__ = [
    "write_outputs",
    "write_stats",
    "url_sort_key",
]


def url_sort_key(item, resolution_map: Optional[Dict[str, Tuple[int, int]]] = None):
    """频道内 URL 排序：白名单免测 → 已知高分辨率 → 未知分辨率 → 其余按连接耗时。

    旧实现只按 elapsed 排序，高分辨率源可能排在未知/低清源之后；且未知分辨率
    （w*h==0）会被默认放行，用户看到的结果里混着大量非 1080P 源。
    """
    url, elapsed = item[0], item[1]
    w, h = (resolution_map or {}).get(url, (0, 0))
    known = w > 0 and h > 0
    return (
        0 if elapsed < 0 else 1,
        0 if known else 1,
        -(w * h) if known else 0,
        elapsed,
    )


def write_stats(stats: Dict[str, Any]) -> None:
    """原子写入 output/stats.json —— 仪表盘唯一数据源（不再解析 log.txt）。"""
    os.makedirs(os.path.dirname(OUTPUT_STATS) or ".", exist_ok=True)
    tmp = OUTPUT_STATS + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(stats, f, ensure_ascii=False, indent=1)
        os.replace(tmp, OUTPUT_STATS)
    except OSError as e:
        live_print(f"⚠️ 写入 stats.json 失败: {e}")
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def write_outputs(valid_results: Dict[str, List[Tuple[str, float]]], cat_order: List[str], chans_in_cat: Dict[str, List[str]], epg_report: list, logs_success: list, logs_fail: list, logs_whitelist: list, logs_blacklist: list, extra_stats: Optional[Dict[str, Any]] = None, adult_results: Optional[Dict[str, List[Tuple[str, float]]]] = None, channel_to_station: Optional[Dict[str, str]] = None, resolution_map: Optional[Dict[str, Tuple[int, int]]] = None, adult_source_urls: Optional[set] = None, adult_configured: bool = False) -> None:
    """写入 M3U/TXT 成品 + 日志文件"""
    if extra_stats is None:
        extra_stats = {}
    if resolution_map is None:
        resolution_map = {}
    live_print("\n━━━ 💾 写入结果文件 ━━━━━━━━━━━━━━━━━━━━━━━━━")

    # 外部 fallback logo 基础 URL
    fallback_logo_base = "https://gh.felicity.ac.cn/https://raw.githubusercontent.com/taksssss/tv/main/icon"

    # 分辨率过滤统计
    reso_filtered = 0
    reso_ok = 0
    reso_unknown = 0
    reso_unknown_filtered = 0
    channels_written = set()
    categories_written = []

    # ── 原子写入：先写临时文件再 rename，防止中途崩溃产生残缺文件 ──
    _tmp_m3u = OUTPUT_M3U + '.tmp'
    _tmp_txt = OUTPUT_TXT + '.tmp'
    try:
        with open(_tmp_m3u, "w", encoding="utf-8") as fm3u, open(_tmp_txt, "w", encoding="utf-8") as ftxt:
            fm3u.write(M3U_HEADER)
            for cat in cat_order:
                cat_written_in_txt = False
                for name in chans_in_cat.get(cat, []):
                    if name in valid_results:
                        # 白名单免测 → 已知高分辨率 → 未知分辨率 → 连接耗时
                        valid_urls = sorted(valid_results[name], key=lambda it: url_sort_key(it, resolution_map))
                        for url, elapsed in valid_urls:
                            # 分辨率过滤
                            res = resolution_map.get(url, (0, 0))
                            w, h = res
                            known = w > 0 and h > 0
                            if known and MIN_RESOLUTION_PIXELS > 0 and w * h < MIN_RESOLUTION_PIXELS:
                                reso_filtered += 1
                                continue
                            if not known:
                                if RESOLUTION_STRICT:
                                    reso_unknown_filtered += 1
                                    continue
                                reso_unknown += 1

                            if not cat_written_in_txt:
                                ftxt.write(f"\n{cat}\n")
                                cat_written_in_txt = True
                                categories_written.append(cat)

                            logo = get_local_logo_url(name)
                            if not logo:
                                logo = f"{fallback_logo_base}/{name}.png"

                            cat_clean = cat.split(',')[0]

                            # EXTINF 含分辨率属性
                            if w > 0 and h > 0:
                                fm3u.write(f'#EXTINF:-1 RESOLUTION={w}x{h} tvg-id="{name}" tvg-name="{name}" tvg-logo="{logo}" group-title="{cat_clean}",{name}\n')
                            else:
                                fm3u.write(f'#EXTINF:-1 tvg-id="{name}" tvg-name="{name}" tvg-logo="{logo}" group-title="{cat_clean}",{name}\n')
                            fm3u.write(f"{url}\n")
                            ftxt.write(f"{name},{url}\n")
                            reso_ok += 1
                            channels_written.add(name)
        # 两个文件都写完，原子替换
        os.replace(_tmp_m3u, OUTPUT_M3U)
        os.replace(_tmp_txt, OUTPUT_TXT)
    except OSError as e:
        live_print(f"❌ 写入 M3U/TXT 失败: {e}")
        for tmp in (_tmp_m3u, _tmp_txt):
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        return

    # 写入限制级内容（按来源分离，活/死都收；只要配置了限制级来源就强制重写，避免陈旧内容残留）
    adult_written = 0
    if adult_configured or adult_source_urls:
        _tmp_adult_m3u = ADULT_M3U + '.tmp'
        _tmp_adult_txt = ADULT_TXT + '.tmp'
        try:
            with open(_tmp_adult_m3u, "w", encoding="utf-8") as fam3u, open(_tmp_adult_txt, "w", encoding="utf-8") as fatxt:
                fam3u.write(M3U_HEADER)
                fatxt.write("📛限制级内容,#genre#\n")
                for name in sorted((adult_results or {}).keys()):
                    valid_urls = sorted(adult_results[name], key=lambda x: (0 if x[1] < 0 else 1, x[1]))
                    for url, elapsed in valid_urls:
                        logo = f"https://gh.felicity.ac.cn/https://raw.githubusercontent.com/taksssss/tv/main/icon/{name}.png"
                        fam3u.write(f'#EXTINF:-1 tvg-id="{name}" tvg-name="{name}" tvg-logo="{logo}" group-title="📛限制级内容",{name}\n')
                        fam3u.write(f"{url}\n")
                        fatxt.write(f"{name},{url}\n")
                        adult_written += 1
            os.replace(_tmp_adult_m3u, ADULT_M3U)
            os.replace(_tmp_adult_txt, ADULT_TXT)
            if adult_written == 0:
                live_print("  ⚠️ 限制级来源已配置，但本次无存活频道 → 已重写为空列表（清除陈旧内容）")
        except OSError as e:
            live_print(f"❌ 写入限制级内容失败: {e}")
            for tmp in (_tmp_adult_m3u, _tmp_adult_txt):
                if os.path.exists(tmp):
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass

    with open(LOG_FILE, "w", encoding="utf-8") as f:
        f.write(f"任务时间: {datetime.now()}\n")
        f.write(f"白名单免测: {len(logs_whitelist)} | 黑名单拦截: {len(logs_blacklist)}\n")
        f.write(f"常规测速有效: {len(logs_success)} | 常规测速失效: {len(logs_fail)}\n\n")

        if epg_report:
            f.write("\n".join(epg_report) + "\n\n")

        if logs_whitelist:
            f.write("✅ 白名单免测:\n" + "\n".join(logs_whitelist) + "\n\n")

        # iptv-api免测日志块已移除

        if logs_blacklist:
            f.write("❌ 黑名单拦截:\n" + "\n".join(logs_blacklist) + "\n\n")

        success_total = len(logs_success)
        if success_total > SUCCESS_LOG_SAMPLE_LIMIT:
            f.write(f"🟢 测速有效源 (采样前 {SUCCESS_LOG_SAMPLE_LIMIT}/{success_total} 条):\n")
            f.write("\n".join(logs_success[:SUCCESS_LOG_SAMPLE_LIMIT]) + "\n")
            f.write(f"  … 其余 {success_total - SUCCESS_LOG_SAMPLE_LIMIT} 条已省略（完整列表见 output/live.m3u）\n\n")
        else:
            f.write("🟢 测速有效源:\n" + "\n".join(logs_success) + "\n\n")
        f.write("🔴 测速失效源:\n" + "\n".join(logs_fail))

    # 附加数据：写入 log.txt 额外统计
    if extra_stats:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write("\n" + "=" * 42 + "\n")
            f.write("📊 补充统计\n" + "=" * 42 + "\n\n")

            # 来源统计
            source_ok = extra_stats.get("source_ok", {})
            source_total = extra_stats.get("source_total", {})
            if source_total:
                f.write("各来源测速结果:\n")
                f.write(f"  {'来源':<50} {'成功':>6} {'总计':>6} {'成功率':>8}\n")
                f.write(f"  {'─'*74}\n")
                for src in sorted(source_total, key=lambda s: source_total[s], reverse=True):
                    ok = source_ok.get(src, 0)
                    total = source_total[src]
                    rate = f"{ok/total*100:.1f}%" if total > 0 else "-"
                    label = src.split("/")[-1][:48]  # 取文件名
                    f.write(f"  {label:<50} {ok:>6} {total:>6} {rate:>8}\n")
                f.write("\n")

            # 失败分类
            fail_counts = extra_stats.get("fail_counts", {})
            if fail_counts:
                f.write("失败原因统计:\n")
                for cat in sorted(fail_counts, key=fail_counts.get, reverse=True):
                    f.write(f"  {cat:<12} {fail_counts[cat]}\n")
                f.write("\n")

            # 频道分类落点统计
            valid_count = extra_stats.get("cat_live_counts", {})
            if valid_count:
                f.write("分类频道存活情况:\n")
                for cat in sorted(valid_count, key=valid_count.get, reverse=True):
                    f.write(f"  {cat:<40} {valid_count[cat]} 个频道\n")
                f.write("\n")

            # 运行时间
            elapsed = extra_stats.get("elapsed_seconds", 0)
            if elapsed:
                f.write(f"总运行时长: {elapsed:.0f} 秒 ({elapsed/60:.1f} 分钟)\n")

    # ── 分辨率过滤结果日志 ──
    if reso_filtered or reso_ok:
        live_print("\n🖥️ 分辨率筛选结果:")
        live_print(f"  ├ 通过 (≥{MIN_RESOLUTION}) .... {reso_ok}")
        live_print(f"  └ 过滤 (<{MIN_RESOLUTION}) .... {reso_filtered}")
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"\n分辨率筛选: 通过={reso_ok}, 过滤={reso_filtered} (阈值={MIN_RESOLUTION})\n")

    live_print("✅ 所有结果文件已生成至 output/ 目录")
    return {
        "output_urls": reso_ok,
        "channels_written": len(channels_written),
        "categories_written": len(categories_written),
        "resolution_filtered_low": reso_filtered,
        "resolution_unknown_kept": reso_unknown,
        "resolution_unknown_filtered_strict": reso_unknown_filtered,
        "adult_urls": adult_written,
    }

