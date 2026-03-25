import re
import logging
from pathlib import Path
from datetime import datetime
from typing import List, Dict, Optional, Iterator, Union

logger = logging.getLogger(__name__)
# 不要在库文件中强制配置日志级别，使用调用方的配置。


def _looks_like_stack_line(line: str) -> bool:
    s = line.strip()
    return bool(s) and (s.startswith('at ') or s.startswith('Caused by') or s.startswith('...') or s.startswith('Suppressed:'))


def _extract_timestamp_from_header(header: str) -> Optional[str]:
    # 尝试在头部提取类似 ISO 格式的时间戳
    m = re.search(r'\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?', header)
    if not m:
        return None
    ts = m.group(0).replace(' ', 'T')
    try:
        dt = datetime.fromisoformat(ts)
        return dt.isoformat()
    except Exception:
        # 返回原始匹配的字符串，作为保守的时间表示
        return ts


def _parse_line_for_record(line: str, file_path: Path) -> Optional[Dict[str, Optional[str]]]:
    # 分离头部与业务数据：头部在前，首个 '||' 之后是业务数据
    split_idx = line.find('||')
    if split_idx == -1:
        logger.warning(f"[{file_path}] Line skipped: missing '||' delimiter: {line!r}")
        return None

    header = line[:split_idx]
    payload = line[split_idx + 2:]  # 跳过 '||'

    # 提取 trace_id（TID）
    tid_match = re.search(r'\[TID:([^\]]+)\]', header)
    trace_id = tid_match.group(1) if tid_match else None

    # 提取时间戳（如果 header 中没有，返回 None）
    timestamp = _extract_timestamp_from_header(header)

    # 拆分字段：按 "||" 分割后的字段，从 1-based 索引来定位
    fields = payload.split('||')
    if len(fields) < 12:
        logger.warning(
            f"[{file_path}] Line skipped: insufficient fields after first '||' (need at least 12, got {len(fields)}): {line!r}"
        )
        return None

    biz_serial = fields[8]   # 第 9 个字段
    status = fields[11]      # 第 12 个字段

    # 12 以后字段作为后续 payload
    post_12_payload = fields[12:]
    payload_text = '||'.join(post_12_payload) if post_12_payload else ''

    record = {
        'timestamp': timestamp,
        'trace_id': trace_id,
        'biz_serial': biz_serial,
        'status': status,
        'raw_content': line.rstrip('\n'),
        'payload': payload_text
    }

    return record


def _iterate_log_files(folder: Union[str, Path], exts: Optional[List[str]]) -> Iterator[Path]:
    root = Path(folder)
    if not root.exists():
        raise FileNotFoundError(f"Log folder not found: {root}")
    # 标准化扩展名，确保以点开头
    if exts is None:
        exts = ['.log']
    normalized_exts = set((e if e.startswith('.') else f".{e}") for e in exts)
    for p in sorted(root.rglob('*')):
        if p.is_file() and p.suffix in normalized_exts:
            yield p


def iterate_log_entries(folder: Union[str, Path], file_exts: Optional[List[str]] = None) -> Iterator[Dict[str, Optional[str]]]:
    """
    逐行遍历日志文件，生成解析后的记录。
    - folder: 日志所在目录
    - file_exts: 需要处理的日志文件扩展名，例如 ['.log', '.txt']
    输出字段：
      {
        'timestamp': ...,        # 字符串 ISO8601 时间，或 None
        'trace_id': ...,         # 提取的 TID，或 None
        'biz_serial': ...,        # 第9字段内容
        'status': ...,            # N/E/S
        'raw_content': ...,       # 当前行原始文本
        'payload': ...              # 依据状态的载荷/错误信息，S 状态会附带堆栈信息
      }
    """
    for file_path in _iterate_log_files(folder, file_exts):
        try:
            with file_path.open('r', encoding='utf-8', errors='ignore') as f:
                # 逐行读取，并在需要时进行前向读取以捕获 Stack Trace
                # 使用一个可回退的 pending_line 机制来处理读取后续堆栈的情况
                line_iter = (ln.rstrip('\n') for ln in f)
                pending_line: Optional[str] = None

                while True:
                    if pending_line is not None:
                        line = pending_line
                        pending_line = None
                    else:
                        try:
                            line = next(line_iter)
                        except StopIteration:
                            break

                    if line is None or line.strip() == "":
                        continue

                    rec = _parse_line_for_record(line, file_path)
                    if rec is None:
                        continue  # 跳过该行

                    # 需要对 S 状态进行上下文捕获：堆栈信息需要从后续行中抓取
                    if rec.get('status') == 'S':
                        stack_lines: List[str] = []
                        while True:
                            try:
                                nxt = next(line_iter)
                            except StopIteration:
                                break
                            nxt_line = nxt.rstrip('\n')
                            if _looks_like_stack_line(nxt_line):
                                stack_lines.append(nxt_line)
                            else:
                                pending_line = nxt_line
                                break
                        if stack_lines:
                            stack_text = '\n'.join(stack_lines)
                            existing_payload = rec.get('payload')
                            if existing_payload:
                                rec['payload'] = str(existing_payload) + "\n" + stack_text
                            else:
                                rec['payload'] = stack_text
                        # 如果没有堆栈信息，也保持已有 payload（可能为空）
                    yield rec
        except Exception as e:
            logger.exception(f"Error while reading log file {file_path}: {e}")
            # 继续处理下一个文件


def parse_springcloud_logs(folder: Union[str, Path], file_exts: Optional[List[str]] = None) -> List[Dict[str, Optional[str]]]:
    """
    便捷封装：将迭代器结果收集为 List[Dict]。
    注意：对于非常大的日志，直接返回 List 可能占用大量内存。若要逐步处理，请直接使用 iterate_log_entries。
    """
    results: List[Dict[str, Optional[str]]] = []
    for rec in iterate_log_entries(folder, file_exts):
        results.append(rec)
    return results


# 示例（仅供本地快速验证；实际使用请在你的应用中按需集成）
if __name__ == "__main__":
    # 简单演示：指定日志目录和扩展名，打印前5条记录
    logging.basicConfig(level=logging.INFO)
    folder_to_scan = "./logs"  # 修改为你的日志目录
    for i, r in enumerate(iterate_log_entries(folder_to_scan, ['.log']), 1):
        print(f"Record {i}: {r}")
        if i >= 5:
            break
