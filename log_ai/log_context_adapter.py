import re
import logging
from pathlib import Path
from typing import List, Dict, Optional, Tuple, Union, Any
from abc import ABC, abstractmethod

logger = logging.getLogger(__name__)


from typing import Any as _Any
Frame = Dict[str, Optional[_Any]]


def parse_stack_trace(stack_text: str) -> List[Frame]:
    """Parse a Java (or JVM language) stack trace into a list of frames.
    Each frame is a dict with keys: 'class', 'method', 'file', 'line'.
    This is a best-effort parser and aims to be tolerant of variations.
    """
    frames: List[Frame] = []
    if not stack_text:
        return frames

    # Patterns to capture typical Java stack frames
    patterns = [
        # at com.example.SomeClass.someMethod(SomeFile.java:123)
        re.compile(r"^\s*at\s+([A-Za-z0-9_$.]+)\.([A-Za-z0-9_$<>]+)\(([^:]+\.java|[^:]+):([0-9]+)\)"),
        # at com.example.SomeClass.someMethod(SomeFile.java:123)
        re.compile(r"^\s*at\s+([A-Za-z0-9_$.]+)\.([A-Za-z0-9_$<>]+)\(([^:]+):([0-9]+)\)"),
    ]

    for line in stack_text.splitlines():
        for pat in patterns:
            m = pat.match(line)
            if m:
                class_name = m.group(1)
                method = m.group(2)
                file_name = m.group(3)
                line_no = int(m.group(4)) if m.group(4) else None
                frames.append({
                    'class': class_name,
                    'method': method,
                    'file': file_name,
                    'line': line_no if line_no is not None else None
                })
                break
    return frames


class AbstractCodeSourceProvider(ABC):
    """Abstract interface for code source adapters.
    Implementations may read from local filesystem, remote git repositories,
    or vector databases in the future.
    """

    @abstractmethod
    def locate_class_file(self, class_name: str) -> Optional[Path]:
        pass

    @abstractmethod
    def extract_context(self, file_path: Path, line_no: int, context_lines: int) -> List[Dict[str, Any]]:
        pass

    @abstractmethod
    def locate_from_stack(self, frames: List[Frame]) -> Optional[Tuple[Path, int]]:
        pass

    @abstractmethod
    def read_lines(self, file_path: Path) -> List[str]:
        pass


class LocalCodeSourceProvider(AbstractCodeSourceProvider):
    """Local filesystem implementation of the code source provider.
    It maps Java-like class names to a local directory layout:
      <repo_root>/src/main/java/com/example/MyClass.java
    """

    def __init__(self, repo_root: Union[str, Path], java_src_subpath: str = 'src/main/java'):
        self.repo_root = Path(repo_root)
        self.java_src_subpath = java_src_subpath.rstrip('/')

    def _class_to_path(self, class_name: str) -> Path:
        rel = class_name.replace('.', '/') + '.java'
        return self.repo_root / self.java_src_subpath / rel

    def locate_class_file(self, class_name: str) -> Optional[Path]:
        p = self._class_to_path(class_name)
        return p if p.exists() else None

    def read_lines(self, file_path: Path) -> List[str]:
        try:
            with file_path.open('r', encoding='utf-8', errors='ignore') as f:
                return f.readlines()
        except Exception as e:
            logger.exception(f"Failed reading source file {file_path}: {e}")
            return []

    def extract_context(self, file_path: Path, line_no: int, context_lines: int) -> List[Dict[str, Optional[str]]]:
        lines = self.read_lines(file_path)
        if not lines or line_no is None:
            return []
        idx = max(0, int(line_no) - 1)
        start = max(0, idx - context_lines)
        end = min(len(lines), idx + context_lines + 1)
        snippet = []
        for i in range(start, end):
            snippet.append({'line': i + 1, 'code': lines[i].rstrip('\n')})
        return snippet

    def locate_from_stack(self, frames: List[Frame]) -> Optional[Tuple[Path, int]]:
        # Try to locate a file using stack frames in order
        for fr in frames:
            file_path = fr.get('file')
            line_no = fr.get('line')
            path_candidate: Optional[Path] = None
            if file_path:
                p = Path(file_path)
                if p.exists():
                    path_candidate = p
            if not path_candidate and isinstance(fr.get('class'), str) and fr.get('class'):
                class_name = fr.get('class')  # type: ignore[assignment]
                p2 = self._class_to_path(class_name)  # type: ignore[arg-type]
                if p2.exists():
                    path_candidate = p2
            if path_candidate and line_no:
                return path_candidate, int(line_no)
        return None


def get_source_code(class_name: str,
                    method_name: str,
                    stack_trace_text: Optional[str] = None,
                    repo_root: Union[str, Path] = '.',
                    context_lines: int = 5) -> Dict[str, Optional[Any]]:
    """获取日志相关的代码上下文信息。

    1) 优先尝试根据 class_name 映射本地文件并定位方法定义位置，提取周边代码。
    2) 若未定位到，则解析 stack_trace_text（若有），根据堆栈定位到文件与行号再提取上下文。
    3) 结果为一个统一结构，方便前端展示与后续扩展。
    """
    provider = LocalCodeSourceProvider(repo_root)
    result: Dict[str, Optional[Any]] = {
        'class_name': class_name,
        'method_name': method_name,
        'source_path': None,
        'line': None,
        'snippet': [],
        'frames': None,
    }

    # 1) 根据 class_name 尝试定位文件与方法定义
    source_path = provider.locate_class_file(class_name)
    line_no: Optional[int] = None
    snippet: List[Dict[str, Optional[str]]] = []
    if source_path:
        # 简单字符串搜索方法名，定位行号
        lines = provider.read_lines(source_path)
        for idx, ln in enumerate(lines, start=1):
            if re.search(r'\b' + re.escape(method_name) + r'\s*\(', ln):
                line_no = idx
                break
        snippet = provider.extract_context(source_path, line_no or 0, context_lines) if line_no else []
        result['source_path'] = str(source_path)
        result['line'] = line_no
        result['snippet'] = snippet

    # 2) 如果未定位或需要堆栈辅助定位，则解析堆栈
    frames: Optional[List[Frame]] = None
    if stack_trace_text:
        frames = parse_stack_trace(stack_trace_text)
        loc = provider.locate_from_stack(frames)
        if loc:
            path_from_stack, line_from_stack = loc
            # 更新右键定位：若原先未定位到代码，则使用堆栈定位
            if result['source_path'] is None:
                result['source_path'] = str(path_from_stack)
            if result['line'] is None:
                result['line'] = line_from_stack
            stack_snippet = provider.extract_context(path_from_stack, line_from_stack, context_lines)
            # 合并堆栈上下文信息到 snippet
            if stack_snippet:
                result['snippet'] = stack_snippet
        result['frames'] = frames

    return result


__all__ = [
    'parse_stack_trace',
    'AbstractCodeSourceProvider',
    'LocalCodeSourceProvider',
    'get_source_code',
]
