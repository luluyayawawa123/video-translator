import sys
import os
import re

def parse_srt(filename):
    with open(filename, 'r', encoding='utf-8-sig') as f:
        content = f.read()
    blocks = re.split(r'\n\n+', content.strip())
    entries = []
    for b in blocks:
        lines = b.split('\n')
        if len(lines) >= 3:
            try:
                idx = int(lines[0].strip())
            except ValueError:
                continue
            time_str = lines[1].strip()
            text = ' '.join(lines[2:]).strip()
            entries.append({'id': idx, 'time': time_str, 'text': text})
    return entries

# 常见计量单位与量词（按长度从长到短排列，优先匹配复合单位）
UNITS = [
    '百分点', '卡路里', '摄氏度',
    '千克', '公斤', '毫克', '厘米', '毫米', '公里', '千米', '英里', '毫升', '加仑',
    '大卡', '焦耳', '千焦', '分钟', '小时', '瓦特', '赫兹',
    '克', '斤', '两', '磅', '吨', '米', '码', '升', '卡',
    '秒', '分', '天', '周', '月', '年',
    '次', '组', '步', '趟', '瓦', '伏', '度', '%',
    '个', '只', '条', '支', '本', '张', '副', '件', '匹', '块'
]

# 行尾介词（不宜单独放在字幕行末）
TAIL_PREPOSITIONS = [
    '在', '对', '对于', '关于', '向', '从', '由', '由于', '通过', '为了', '给', '作为', '以'
]

# 行尾连词（排除以“不同/共同/认同”等结尾的误报）
TAIL_CONJUNCTIONS = [
    '和', '及', '与', '或者', '以及', '而且', '并且'
]

# 行首弱附着残词（不宜单独作为下一屏开头）
HEAD_PARTICLES = ['的', '地', '得', '着', '过']
# “了”单独判断，避开“了解”、“了结”等词
EXCLUDE_LIAO = ('了解', '了结', '了然', '了不得')

RE_NUMBER_END = re.compile(r'\d+(?:\.\d+)?$')
RE_CLEAN_TAIL = re.compile(r'[\s，。！？、…—「」『』\"\'\(\)（）]+$')
RE_CLEAN_HEAD = re.compile(r'^[\s，。！？、…—「」『』\"\'\(\)（）]+')

def check_dangling(srt_path, report_path=None):
    if not os.path.exists(srt_path):
        print(f"Error: File not found: {srt_path}")
        return 0

    entries = parse_srt(srt_path)
    issues = []

    for i in range(len(entries) - 1):
        curr = entries[i]
        nxt = entries[i + 1]

        t_curr = RE_CLEAN_TAIL.sub('', curr['text'])
        t_nxt = RE_CLEAN_HEAD.sub('', nxt['text'])

        if not t_curr or not t_nxt:
            continue

        # 检查 1：数值与量词/单位被跨行拆分（最严重痛点，如 1.6 / 克，2.5 / 公斤）
        if RE_NUMBER_END.search(t_curr):
            unit_found = None
            for u in UNITS:
                if t_nxt.startswith(u):
                    unit_found = u
                    break
            if unit_found:
                issues.append({
                    'type': '数值与单位跨行撕裂',
                    'severity': '高',
                    'id_curr': curr['id'],
                    'text_curr': curr['text'],
                    'id_nxt': nxt['id'],
                    'text_nxt': nxt['text'],
                    'desc': f'上一行末尾为数值，下一行开头为单位「{unit_found}」，导致数值与单位拆分'
                })
                continue

        # 检查 2：上一行以介词悬空收尾
        for prep in TAIL_PREPOSITIONS:
            if t_curr.endswith(prep):
                issues.append({
                    'type': '行尾介词悬挂',
                    'severity': '中',
                    'id_curr': curr['id'],
                    'text_curr': curr['text'],
                    'id_nxt': nxt['id'],
                    'text_nxt': nxt['text'],
                    'desc': f'上一行末尾以介词「{prep}」收尾，语义未完即切屏'
                })
                break

        # 检查 3：上一行以并列连词悬空收尾
        for conj in TAIL_CONJUNCTIONS:
            if t_curr.endswith(conj):
                issues.append({
                    'type': '行尾连词悬挂',
                    'severity': '中',
                    'id_curr': curr['id'],
                    'text_curr': curr['text'],
                    'id_nxt': nxt['id'],
                    'text_nxt': nxt['text'],
                    'desc': f'上一行末尾以连词「{conj}」收尾，建议顺延至下一行句首'
                })
                break

        # 检查 4：上一行以定语助词「的」悬空结尾（排除句末语气词“是...的”）
        if t_curr.endswith('的'):
            # 如果整句是 "是...的" 结构，通常是口语完整陈述，不算断裂
            if not ('是' in t_curr and len(t_curr) >= 4):
                issues.append({
                    'type': '行尾定语助词悬挂',
                    'severity': '中',
                    'id_curr': curr['id'],
                    'text_curr': curr['text'],
                    'id_nxt': nxt['id'],
                    'text_nxt': nxt['text'],
                    'desc': f'上一行末尾以助词「的」收尾，修饰语与后文中心语被割裂'
                })

        # 检查 5：下一行以孤立助词开头
        for hp in HEAD_PARTICLES:
            if t_nxt.startswith(hp):
                issues.append({
                    'type': '行首助词落单',
                    'severity': '高',
                    'id_curr': curr['id'],
                    'text_curr': curr['text'],
                    'id_nxt': nxt['id'],
                    'text_nxt': nxt['text'],
                    'desc': f'下一行开头以助词「{hp}」孤立开头'
                })
                break
        if t_nxt.startswith('了') and not any(t_nxt.startswith(ex) for ex in EXCLUDE_LIAO):
            issues.append({
                'type': '行首助词落单',
                'severity': '高',
                'id_curr': curr['id'],
                'text_curr': curr['text'],
                'id_nxt': nxt['id'],
                'text_nxt': nxt['text'],
                'desc': '下一行开头以动态助词「了」孤立开头'
            })

    # 输出报告
    report_lines = []
    report_lines.append("=" * 60)
    report_lines.append("字幕悬空词与断句静态排查报告")
    report_lines.append(f"检查文件: {srt_path}")
    report_lines.append(f"总字幕数: {len(entries)} 条")
    report_lines.append(f"发现可疑断句项: {len(issues)} 处")
    report_lines.append("=" * 60 + "\n")

    if not issues:
        report_lines.append("【通过】未发现明显的数值单位撕裂、行尾介词/连词悬挂或行首残词问题。\n")
    else:
        for idx, item in enumerate(issues, 1):
            report_lines.append(f"[{idx}] 【{item['type']}】(优先级: {item['severity']})")
            report_lines.append(f"    问题说明: {item['desc']}")
            report_lines.append(f"    上一行 [{item['id_curr']}]: {item['text_curr']}")
            report_lines.append(f"    下一行 [{item['id_nxt']}]: {item['text_nxt']}\n")

    report_content = '\n'.join(report_lines)

    if report_path:
        with open(report_path, 'w', encoding='utf-8') as f:
            f.write(report_content)
        print(f"Report saved to: {report_path}")
    else:
        print(report_content)

    return len(issues)

if __name__ == '__main__':
    if len(sys.argv) < 2:
        print("Usage: python check_dangling.py <srt_path> [report_path]")
        sys.exit(1)

    srt = sys.argv[1]
    rpt = sys.argv[2] if len(sys.argv) > 2 else "dangling_report.txt"
    check_dangling(srt, rpt)
