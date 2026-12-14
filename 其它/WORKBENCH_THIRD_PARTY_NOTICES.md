# ReviewDesk Reading 0.8.0 — third-party notices

ReviewDesk application source is MIT licensed. Components retain their own licenses; they are not all MIT.
Python is bundled with the Windows executable. The end user does not install Python, Node.js or Qt.
This application includes the Ruff executable and CodeMirror editor. It does not bundle PySide6 or Qt.

- Python 3.14.6: PSF license and bundled third-party notices; see licenses/PYTHON-LICENSE.txt.
- PyInstaller: GPL with its bootloader exception; its full installed license is included.
- Inno Setup: installer compiler license in licenses/INNO-SETUP-LICENSE.txt.
- DeepSeek and OpenAI: optional external paid services, not bundled models. No API key is shipped.

The Vue/Markdown production dependency closure is conservatively listed even when tree shaking removes some code.
The original license texts and machine-readable versions are in _internal/licenses/.

| Component | Version | License | Role |
| --- | --- | --- | --- |
| fastapi | 0.141.1 | MIT | runtime |
| starlette | 1.6.0 | BSD-3-Clause | runtime |
| pydantic | 2.13.5 | MIT | runtime |
| pydantic_core | 2.46.5 | MIT | runtime |
| annotated-types | 0.8.0 | MIT | runtime |
| annotated-doc | 0.0.5 | MIT | runtime |
| typing_extensions | 4.16.0 | PSF-2.0 | runtime |
| typing-inspection | 0.4.4 | MIT | runtime |
| anyio | 4.15.1 | MIT | runtime |
| idna | 3.20 | BSD-3-Clause | runtime |
| uvicorn | 0.53.0 | BSD-3-Clause | runtime |
| click | 8.5.0 | BSD-3-Clause | runtime |
| h11 | 0.16.0 | MIT | runtime |
| ruff | 0.17.2 | MIT | runtime |
| ty | 1.4.0 | See included text | runtime |
| httpx | 0.28.1 | BSD-3-Clause | runtime |
| httpcore | 1.0.9 | BSD-3-Clause | runtime |
| certifi | 2026.7.22 | MPL-2.0 | runtime |
| setuptools | 84.0.0 | MIT | runtime |
| PyInstaller | 6.22.2 | GPLv2-or-later with a special exception which allows to use PyInstaller to build and distribute non-free programs (including commercial ones) | build tool / bootloader |
| pyinstaller-hooks-contrib | 2026.7 | See included text | build tool / bootloader |
| altgraph | 0.17.5 | MIT | build tool / bootloader |
| packaging | 26.3 | Apache-2.0 OR BSD-2-Clause | build tool / bootloader |
| pywin32-ctypes | 0.2.3 | BSD-3-Clause | build tool / bootloader |
| pefile | 2024.8.26 | MIT | build tool / bootloader |
| @babel/helper-string-parser | 7.29.7 | MIT | production dependency closure; tree shaking may omit unused modules |
| @babel/helper-validator-identifier | 7.29.7 | MIT | production dependency closure; tree shaking may omit unused modules |
| @babel/parser | 7.29.9 | MIT | production dependency closure; tree shaking may omit unused modules |
| @babel/types | 7.29.8 | MIT | production dependency closure; tree shaking may omit unused modules |
| @codemirror/autocomplete | 6.20.4 | MIT | production dependency closure; tree shaking may omit unused modules |
| @codemirror/commands | 6.11.1 | MIT | production dependency closure; tree shaking may omit unused modules |
| @codemirror/lang-python | 6.2.1 | MIT | production dependency closure; tree shaking may omit unused modules |
| @codemirror/language | 6.13.1 | MIT | production dependency closure; tree shaking may omit unused modules |
| @codemirror/lint | 6.9.8 | MIT | production dependency closure; tree shaking may omit unused modules |
| @codemirror/merge | 6.13.0 | MIT | production dependency closure; tree shaking may omit unused modules |
| @codemirror/search | 6.7.2 | MIT | production dependency closure; tree shaking may omit unused modules |
| @codemirror/state | 6.7.6 | MIT | production dependency closure; tree shaking may omit unused modules |
| @codemirror/streamparser | 6.0.0 | MIT | production dependency closure; tree shaking may omit unused modules |
| @codemirror/view | 6.43.15 | MIT | production dependency closure; tree shaking may omit unused modules |
| @jridgewell/sourcemap-codec | 1.6.0 | MIT | production dependency closure; tree shaking may omit unused modules |
| @lezer/common | 1.5.5 | MIT | production dependency closure; tree shaking may omit unused modules |
| @lezer/highlight | 1.2.5 | MIT | production dependency closure; tree shaking may omit unused modules |
| @lezer/lr | 1.4.12 | MIT | production dependency closure; tree shaking may omit unused modules |
| @lezer/python | 1.1.19 | MIT | production dependency closure; tree shaking may omit unused modules |
| @marijn/find-cluster-break | 1.0.4 | MIT | production dependency closure; tree shaking may omit unused modules |
| @vue/compiler-core | 3.5.43 | MIT | production dependency closure; tree shaking may omit unused modules |
| entities | 7.0.1 | BSD-2-Clause | production dependency closure; tree shaking may omit unused modules |
| @vue/compiler-dom | 3.5.43 | MIT | production dependency closure; tree shaking may omit unused modules |
| @vue/compiler-sfc | 3.5.43 | MIT | production dependency closure; tree shaking may omit unused modules |
| @vue/compiler-ssr | 3.5.43 | MIT | production dependency closure; tree shaking may omit unused modules |
| @vue/reactivity | 3.5.43 | MIT | production dependency closure; tree shaking may omit unused modules |
| @vue/runtime-core | 3.5.43 | MIT | production dependency closure; tree shaking may omit unused modules |
| @vue/runtime-dom | 3.5.43 | MIT | production dependency closure; tree shaking may omit unused modules |
| @vue/server-renderer | 3.5.43 | MIT | production dependency closure; tree shaking may omit unused modules |
| @vue/shared | 3.5.43 | MIT | production dependency closure; tree shaking may omit unused modules |
| argparse | 3.0.2 | PSF-2.0 | production dependency closure; tree shaking may omit unused modules |
| codemirror | 6.0.2 | MIT | production dependency closure; tree shaking may omit unused modules |
| crelt | 1.0.7 | MIT | production dependency closure; tree shaking may omit unused modules |
| csstype | 3.2.3 | MIT | production dependency closure; tree shaking may omit unused modules |
| entities | 8.1.0 | BSD-2-Clause | production dependency closure; tree shaking may omit unused modules |
| estree-walker | 2.0.2 | MIT | production dependency closure; tree shaking may omit unused modules |
| linkify-it | 6.1.0 | MIT | production dependency closure; tree shaking may omit unused modules |
| magic-string | 0.30.21 | MIT | production dependency closure; tree shaking may omit unused modules |
| markdown-it | 15.0.2 | MIT | production dependency closure; tree shaking may omit unused modules |
| mdurl | 2.1.0 | MIT | production dependency closure; tree shaking may omit unused modules |
| nanoid | 3.3.19 | MIT | production dependency closure; tree shaking may omit unused modules |
| picocolors | 1.1.1 | ISC | production dependency closure; tree shaking may omit unused modules |
| postcss | 8.5.28 | MIT | production dependency closure; tree shaking may omit unused modules |
| punycode.js | 2.3.1 | MIT | production dependency closure; tree shaking may omit unused modules |
| source-map-js | 1.2.1 | BSD-3-Clause | production dependency closure; tree shaking may omit unused modules |
| style-mod | 4.1.4 | MIT | production dependency closure; tree shaking may omit unused modules |
| uc.micro | 3.0.0 | MIT | production dependency closure; tree shaking may omit unused modules |
| vue | 3.5.43 | MIT | production dependency closure; tree shaking may omit unused modules |
| w3c-keyname | 2.2.8 | MIT | production dependency closure; tree shaking may omit unused modules |
