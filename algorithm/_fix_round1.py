"""一次性修补脚本（改完即删）：把首轮测试暴露出来的真 bug 补上。

原则：只改"实现确实错"的地方，不改测试去迁就实现。
"""

import io
import os

ROOT = os.path.dirname(os.path.abspath(__file__))


def patch(rel, pairs):
    path = os.path.join(ROOT, rel)
    text = io.open(path, encoding="utf-8").read()
    for old, new in pairs:
        if old not in text:
            raise SystemExit("没找到待替换片段（%s）：%r" % (rel, old[:80]))
        if text.count(old) != 1:
            raise SystemExit("待替换片段不唯一（%s）：%r" % (rel, old[:80]))
        text = text.replace(old, new)
    io.open(path, "w", encoding="utf-8", newline="\n").write(text)
    print("patched", rel)


# 1) 题型别名：上游四家写法不同，缺一个就整组失配
patch("unipus_algorithm/model.py", [(
    'def kind_of_data_type(data_type: str, fallback: str = KIND_UNKNOWN) -> str:',
    '''# 上游四家的写法互不相同：NealJun/Uer 用 `bankedcloze`/`scoopselection`，
# Duster-Cule 用 `material-banked-cloze`/`short_answer`，dummerchen 用 `itest-section`。
# 别名不补齐的后果是"同一个题型在不同页面被判成 unknown"，然后把整组题的答案错位地
# 塞给下一组 —— 对齐打分只能救回一部分，最省事的做法是这里一次列全。
DATA_TYPE_MAP.update({
    "bankedcloze": KIND_BANKED,
    "banked-cloze": KIND_BANKED,
    "cloze": KIND_BANKED,
    "scoopcloze": KIND_BANKED,
    "scoopselection": KIND_SINGLE,
    "singlechoice": KIND_SINGLE,
    "multi-choice": KIND_MULTI,
    "checkbox": KIND_MULTI,
    "tf": KIND_TF,
    "true-false": KIND_TF,
    "judge": KIND_TF,
    "textmatch": KIND_PAIRS,
    "match": KIND_PAIRS,
    "matching": KIND_PAIRS,
    "paragraphmatch": KIND_PAIRS,
    "shortanswer": KIND_SHORT,
    "short-answer": KIND_SHORT,
    "scoopquestions": KIND_SHORT,
    "sentencesforrecord": KIND_SPEAKING,
    "sentenceforrecord": KIND_SPEAKING,
    "speaking": KIND_SPEAKING,
    "record": KIND_RECORD,
    "dropdown": KIND_DROPDOWN,
    "select": KIND_DROPDOWN,
})


def kind_of_data_type(data_type: str, fallback: str = KIND_UNKNOWN) -> str:''',
)])

# 2) letter_of 加"包含关系"：AI 常写 "Banana"，选项是 "Banana split"
patch("unipus_algorithm/model.py", [(
    """        target = clean_option_text(raw)
        best: Optional[Tuple[float, str]] = None
        for i, opt in enumerate(self.options):
            if i >= 26:
                break
            letter = chr(65 + i)
            score = similarity(target, clean_option_text(opt))""",
    """        target = clean_option_text(raw)
        best: Optional[Tuple[float, str]] = None
        for i, opt in enumerate(self.options):
            if i >= 26:
                break
            letter = chr(65 + i)
            candidate = clean_option_text(opt)
            score = similarity(target, candidate)
            # 包含关系单独给分：模型答 "Banana"、选项写 "Banana split" 时，字面相似度
            # 只有 0.6 上下，会掉到 fuzzy 阈值以下；而人一眼就知道它指的是 B。
            if target and candidate and (target in candidate or candidate in target):
                overlap = min(len(target), len(candidate)) / max(len(target), len(candidate))
                score = max(score, 0.75 + 0.2 * overlap)""",
)])

# 3) strip_html 处理 &nbsp; 与连续空白（此前会把 "\xa0" 原样留下来，导致选项对不上）
patch("unipus_algorithm/text.py", [(
    """    out = html.unescape(out)
    return out""",
    """    out = html.unescape(out)
    # &nbsp; 解出来是 U+00A0，它既不是空格也不被折叠，会让"Apple pie"与"Apple  pie"
    # 永远比不相等；这里统一成普通空格并折叠连续空白。
    out = out.replace("\\xa0", " ").replace("\\u3000", " ")
    return _MULTI_SPACE.sub(" ", out).strip()""",
)])

# 4) 编号字母：字母必须真的是本小题的一个选项（"2. E" 在四选项题里是幻觉）
patch("unipus_algorithm/answer_parsing.py", [(
    """    for number, letter in zip(numbers, [letter for _, letter in pairs]):
        index = number - base
        if 0 <= index < total:
            out[index] = letter.upper()
    return out""",
    """    for number, letter in zip(numbers, [letter for _, letter in pairs]):
        index = number - base
        option_index = ord(letter.upper()) - 65
        if 0 <= index < total and 0 <= option_index < max(option_count, 1):
            out[index] = letter.upper()
    return out""",
)])

# 5) 排序题：`1. C 2. A 3. B` 里的数字是"项号"，字母才是顺序
patch("unipus_algorithm/answer_parsing.py", [(
    """        numbers = [int(n) for n in re.findall(r"\\d{1,2}", body)]
        letters = [ch for ch in strip_all(body).upper() if "A" <= ch <= "Z"]
        if len(numbers) >= min(2, item_count) and (not letters or len(numbers) >= len(letters)):""",
    """        numbers = [int(n) for n in re.findall(r"\\d{1,2}", body)]
        letters = [ch for ch in strip_all(body).upper() if "A" <= ch <= "Z"]
        # 形如 `1. C\\n2. A\\n3. B`：数字是从 1 开始的连续项号，字母才是真正的顺序。
        # 旧逻辑把数字当顺序、把字母当噪声，结果把"按 C→A→B 排"读成"按原顺序排"。
        labelled = (numbers == list(range(1, item_count + 1)) and len(letters) == item_count)
        if not labelled and len(numbers) >= min(2, item_count) and (
                not letters or len(numbers) >= len(letters)):""",
)])

# 6) 配对：允许 `0->B` / `1→A` 这种箭头写法
patch("unipus_algorithm/answer_parsing.py", [(
    '''    for left, right in re.findall(r"(\\d{1,2})\\s*[-–—=:：)）]*\\s*([A-Za-z])", body):''',
    '''    for left, right in re.findall(r"(\\d{1,2})\\s*[-–—=:：>→)）]*\\s*([A-Za-z])", body):''',
), (
    '''        for left, right in re.findall(r"([A-Za-z])\\s*[-–—=:：)）]*\\s*(\\d{1,2})", body):''',
    '''        for left, right in re.findall(r"([A-Za-z])\\s*[-–—=:：>→)）]*\\s*(\\d{1,2})", body):''',
)])

# 7) 参考文本：编号项若是纯字母，也要做 OCR 连写纠正（`1. CC` -> `C`）
patch("unipus_algorithm/answer_parsing.py", [(
    """            match = re.match(r"^\\d{1,2}\\s*[.、)）]\\s*(.*)$", line)
            if match:
                out.append(_strip_word_noise(match.group(1)))""",
    """            match = re.match(r"^\\d{1,2}\\s*[.、)）]\\s*(.*)$", line)
            if match:
                body = _strip_word_noise(match.group(1))
                if body and len(body) <= 3 and body.isalpha():
                    body = _fix_double_c(body)
                out.append(body)""",
)])

# 8) answers_for 统一回空表（此前回 None，调用方要多写一层判空，容易漏）
patch("unipus_algorithm/official.py", [(
    '''    def answers_for(self, group_index: int) -> Optional[List[List[str]]]:
        """取某大题的答案（每个小问一组值）；没对齐成功回 None。"""
        for result in self.results:
            if result.group_index == group_index:
                return list(result.values) if result.accepted else None
        return None''',
    '''    def answers_for(self, group_index: int) -> List[List[str]]:
        """取某大题的答案（每个小问一组值）；没对齐成功回空表。

        这里统一回 `[]` 而不是 None：调用方（pipeline / 主程序）只写 `if not values`，
        少一层 `is None` 判断就少一次"忘了判空"的空指针。
        """
        for result in self.results:
            if result.group_index == group_index:
                return list(result.values) if result.accepted else []
        return []''',
)])

# 9) 目标正确率：接受已经解析过的区间元组（pipeline -> accuracy 内部会二次解析）
patch("unipus_algorithm/model.py", [(
    """    if raw is None:
        raise ValueError("目标正确率不能为空")
    text = str(raw).strip()""",
    """    if raw is None:
        raise ValueError("目标正确率不能为空")
    if isinstance(raw, (tuple, list)):
        # 上层已经解析成 (下限, 上限) 再传下来是常见形态，这里直接接受，
        # 免得调用方为了"再进一层"而把元组拼成字符串又解析一遍。
        if len(raw) != 2:
            raise ValueError("目标正确率区间要恰好两个数（下限、上限）")
        raw = f"{raw[0]}-{raw[1]}"
    text = str(raw).strip()""",
)])

print("all patches applied")
