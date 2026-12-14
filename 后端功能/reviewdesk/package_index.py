"""Offline PyPI name completion and explicitly requested public metadata lookups."""

import http.client
import json
import os
import re
import tempfile
import threading
import time
import zlib
from concurrent.futures import Future
from functools import lru_cache
from pathlib import Path

_HOST = 'pypi.org'
_FILE = 'pypi-projects-v1.txt'
_TTL = 24 * 3600
_MIB = 1024 * 1024
_MAX_CACHE = 48 * _MIB
_LIMIT = 50
_UPDATE = threading.Lock()
_PENDING: dict[Path, Future[bool]] = {}
_NAME = re.compile(r'[a-zA-Z0-9](?:[a-zA-Z0-9._-]{0,178}[a-zA-Z0-9])?')
_QUERY = re.compile(r'[a-zA-Z0-9._-]{1,180}')
_LINK = re.compile(rb"""<a\s+href=["'](?:https://pypi\.org)?/simple/([a-z0-9][a-z0-9-]{0,179})/["']""")
_SENSITIVE = re.compile(r'(?:sk-|gh[pousr][_-]|github[_-]pat[_-]|AIza|AKIA)[A-Za-z0-9_-]{16,}', re.IGNORECASE)
# Small hand-curated suggestions, independent of the complete per-user PyPI cache.
_SUGGESTIONS: list[str] = [
    'requests', 'numpy', 'pandas', 'matplotlib', 'scipy', 'pillow', 'openpyxl', 'beautifulsoup4',
    'flask', 'django', 'fastapi', 'httpx', 'pyyaml', 'python-dotenv', 'opencv-python',
    'scikit-learn', 'torch', 'tensorflow', 'jupyter', 'notebook', 'seaborn', 'plotly', 'pyside6',
    'pyqt6', 'pygame', 'rich', 'tqdm', 'pytest', 'black', 'ruff', 'sqlalchemy', 'scrapy', 'selenium',
    'aiohttp', 'uvicorn', 'playwright', 'xlrd', 'sympy', 'pip', 'setuptools', 'wheel', 'pyinstaller',
    'pydantic', 'transformers', 'openai', 'langchain', 'streamlit', 'python-docx', 'pymysql', 'pyspark',
    'torchvision', 'torchaudio', 'tensorflow-cpu', 'keras', 'ultralytics', 'opencv-contrib-python',
    'opencv-python-headless', 'scikit-image', 'onnx', 'onnxruntime', 'onnxruntime-gpu', 'open3d',
    'mediapipe', 'imageio', 'imageio-ffmpeg', 'moviepy', 'librosa', 'soundfile', 'sounddevice',
    'pyaudio', 'pygame-ce', 'pyglet', 'panda3d', 'mujoco', 'gymnasium', 'stable-baselines3',
    'pybullet', 'xgboost', 'lightgbm', 'catboost', 'polars', 'statsmodels', 'pyarrow', 'networkx',
    'ipython', 'ipykernel', 'jupyterlab', 'dash', 'bokeh', 'pyecharts', 'wordcloud', 'jieba',
    'nltk', 'spacy', 'gensim', 'sentence-transformers', 'datasets', 'accelerate', 'huggingface-hub',
    'tokenizers', 'safetensors', 'ollama', 'anthropic', 'langchain-openai', 'gradio', 'chromadb',
    'faiss-cpu', 'pymupdf', 'pypdf', 'pdfplumber', 'reportlab', 'python-pptx', 'xlsxwriter',
    'pyqt5', 'pyqtgraph', 'pyside6-essentials', 'customtkinter', 'kivy', 'wxpython', 'pywin32',
    'pyautogui', 'keyboard', 'pynput', 'pyserial', 'psutil', 'pyperclip', 'paramiko', 'redis',
    'mysql-connector-python', 'psycopg2-binary', 'pymongo', 'alembic', 'celery', 'djangorestframework',
    'flask-cors', 'flask-sqlalchemy', 'jinja2', 'starlette', 'websockets', 'websocket-client',
    'requests-toolbelt', 'requests-cache', 'urllib3', 'cryptography', 'certifi', 'chardet', 'idna',
    'lxml', 'html5lib', 'pyjwt', 'protobuf', 'grpcio', 'boto3', 'pycryptodome', 'httpcore',
    'click', 'typer', 'loguru', 'pytest-cov', 'pytest-asyncio', 'coverage', 'mypy', 'isort', 'ty',
    'pylint', 'flake8', 'typing-extensions', 'python-dateutil', 'pytz', 'packaging', 'virtualenv',
]


def _normalize(name: str) -> str:
    return re.sub(r'[-_.]+', '-', name).lower()


def _body(path: str, accept: str, wire_limit: int, data_limit: int, seconds: int):
    """Stream bounded HTTPS GET responses. No proxies, cookies, credentials or redirects."""
    deadline = time.monotonic() + seconds
    connection = http.client.HTTPSConnection(_HOST, timeout=min(8, seconds))
    try:
        connection.request('GET', path, headers={
            'Accept': accept, 'Accept-Encoding': 'gzip', 'User-Agent': 'ReviewDeskDesktop/package-index',
        })
        with connection.getresponse() as response:
            if response.status == 404:
                raise ValueError('PyPI 上未找到该包，请检查包名。')
            if response.status != 200:
                raise ValueError(f'PyPI 返回 HTTP {response.status}，请稍后重试。')
            encoding = response.getheader('Content-Encoding', 'identity').lower()
            if encoding not in ('identity', 'gzip'):
                raise ValueError('PyPI 的响应编码不受支持。')
            expected = response.length
            if expected is not None and not 0 <= expected <= wire_limit:
                raise ValueError('PyPI 响应超过下载限制。')
            decoder = zlib.decompressobj(16 + zlib.MAX_WBITS) if encoding == 'gzip' else None
            wire = total = 0
            while True:
                if time.monotonic() > deadline:
                    raise ValueError('PyPI 请求超时，请稍后重试。')
                raw = response.read1(64 * 1024)
                if not raw:
                    break
                wire += len(raw)
                if wire > wire_limit:
                    raise ValueError('PyPI 响应超过下载限制。')
                while raw:
                    chunk = decoder.decompress(raw, min(_MIB, data_limit - total + 1)) if decoder else raw
                    raw = decoder.unconsumed_tail if decoder else b''
                    total += len(chunk)
                    if total > data_limit:
                        raise ValueError('PyPI 解压后的内容过大。')
                    if chunk:
                        yield chunk
            if (expected is not None and wire != expected) or (decoder and (not decoder.eof or decoder.unused_data)):
                raise ValueError('PyPI 响应不完整，请重试。')
    except (OSError, http.client.HTTPException, zlib.error):
        raise ValueError('暂时无法连接 PyPI 或响应不完整，请检查网络后重试。') from None
    finally:
        connection.close()


def _index() -> bytes:
    """Extract canonical project paths from PyPI's HTML Simple API a chunk at a time."""
    data = bytearray(b'\n')
    tail = b''
    closed = False
    for chunk in _body('/simple/', 'application/vnd.pypi.simple.v1+html', 24 * _MIB, 128 * _MIB, 1800):
        content, end, tail = (tail + chunk).rpartition(b'>')
        if len(tail) > 8192:
            raise ValueError('PyPI 索引结构异常。')
        if not end:
            continue
        closed |= b'</html' in content
        for name in _LINK.findall(content):
            if not name.endswith(b'-'):
                data.extend(name)
                data.append(10)
        if len(data) > _MAX_CACHE:
            raise ValueError('PyPI 索引超过本地缓存上限。')
    if len(data) == 1 or not closed:
        raise ValueError('PyPI 索引为空或不完整，已保留原有缓存。')
    return bytes(data)


@lru_cache(maxsize=2)
def _read(path: Path, stamp: int, size: int) -> bytes:
    if not 1 < size <= _MAX_CACHE:
        return b''
    with path.open('rb') as handle:
        data = handle.read(size + 1)
    return data if len(data) == size and data.startswith(b'\n') and data.endswith(b'\n') else b''


def _cached(path: Path) -> tuple[bytes, float]:
    try:
        if path.is_symlink():
            return b'', 0
        stat = path.stat()
        return _read(path, stat.st_mtime_ns, stat.st_size), stat.st_mtime
    except OSError:
        return b'', 0


def update_index(directory: Path) -> bool:
    """Refresh at most daily on a worker. An offline or failed refresh leaves old data intact."""
    path = Path(directory) / _FILE
    # A new window may reopen while its predecessor's daemon is still downloading.
    with _UPDATE:
        pending = _PENDING.get(path)
        if pending is None:
            task: Future[bool] = Future()
            _PENDING[path] = task
    if pending is not None:
        return pending.result()
    try:
        changed = _refresh(path)
        task.set_result(changed)
        return changed
    except Exception as error:
        task.set_exception(error)
        raise
    finally:
        with _UPDATE:
            del _PENDING[path]


def _refresh(path: Path) -> bool:
    try:
        old, stamp = _cached(path)
        if old and 0 <= time.time() - stamp < _TTL:
            return False
        data = _index()
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='pypi-', delete_on_close=False) as stage:
            stage.write(data)
            stage.close()
            os.replace(stage.name, path)
        _cached(path)
        return old != data
    except OSError:
        raise ValueError('无法更新本机包名缓存，请检查工作台目录权限。') from None


def _find(data: bytes, query: bytes, *, prefix: bool, limit: int):
    needle = b'\n' + query if prefix else query
    start = 0
    for _ in range(limit):
        match = data.find(needle, start)
        if match < 0:
            return
        left = match + 1 if prefix else data.rfind(b'\n', 0, match) + 1
        right = data.find(b'\n', left)
        if right < 0:
            return
        start = right
        if right - left <= 180:
            name = data[left:right].decode('ascii', 'replace')
            if _NAME.fullmatch(name):
                yield name


def search_packages(directory: Path, query: str) -> list[str]:
    """Never access the network. Prefer exact names, then prefixes, then substring matches."""
    query = query.strip()
    if not query:
        return _SUGGESTIONS[:_LIMIT]
    if not _QUERY.fullmatch(query):
        return []
    query = _normalize(query)
    data, _ = _cached(Path(directory) / _FILE)
    encoded = query.encode('ascii')
    starters = [name for name in _SUGGESTIONS if query in name]
    prefixes = [name for name in starters if name.startswith(query)]
    contained = [name for name in starters if not name.startswith(query)]
    prefixes.extend(_find(data, encoded, prefix=True, limit=_LIMIT))
    if len(prefixes) < _LIMIT:
        contained.extend(_find(data, encoded, prefix=False, limit=2 * _LIMIT))
    rows = dict.fromkeys(prefixes + contained)
    if query in rows or (len(prefixes) >= _LIMIT and b'\n' + encoded + b'\n' in data):
        rows.pop(query, None)
        return [query, *rows][:_LIMIT]
    return list(rows)[:_LIMIT]


def package_details(name: str) -> dict[str, str]:
    """Read public metadata for a single validated name, with a short in-memory cache."""
    if not isinstance(name, str) or not _NAME.fullmatch(name) or _SENSITIVE.fullmatch(_normalize(name)):
        raise ValueError('请输入一个有效的 PyPI 包名，不含版本、网址或命令参数。')
    return dict(_details(_normalize(name), int(time.time() // 600)))


@lru_cache(maxsize=96)
def _details(name: str, bucket: int) -> dict[str, str]:
    raw = b''.join(_body(f'/pypi/{name}/json', 'application/json', 4 * _MIB, 16 * _MIB, 12))
    try:
        info = json.loads(raw)['info']
        package, version = info['name'], info['version']
        summary = info.get('summary') or ''
        if (not _NAME.fullmatch(package) or _normalize(package) != name
                or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9.!+_-]{0,119}', version)
                or not isinstance(summary, str)):
            raise ValueError()
    except (KeyError, ValueError, TypeError, RecursionError):
        raise ValueError('PyPI 返回的包名、版本或简介无效。') from None
    summary = ' '.join(summary[:2000].split())
    return {'name': name, 'version': version, 'summary': ''.join(c for c in summary if c.isprintable())[:500]}
