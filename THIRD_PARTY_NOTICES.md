# Third-party notices

Trigami itself is MIT licensed (see `LICENSE`). The Windows program (`trigami.exe`) and the installer
(`Trigami-Setup-<version>.exe`) also contain or install the third-party software listed here. Each item keeps its own
license and copyright. This file is installed next to the program (`THIRD_PARTY_NOTICES.md` in the install folder) and
is also inside the portable `trigami.exe`.

License data below was read from the packages installed in the build environment (their `METADATA` and license files)
for build 38a. When a package is updated, update this file in the same commit (`tests/test_packaging.py` checks that the
important names are present).

## 1. Bundled programs the installer puts under `tools\`

The installer copies these two programs to `<install folder>\tools\`. Trigami uses its own copies only when the
computer has no `git` or `rg` of its own. Both are the unmodified official release files, downloaded at build time and
checked against a pinned SHA-256 (`packaging/bundled_tools.py`).

### MinGit (Git for Windows) 2.56.0.4, 64-bit

- Location: `tools\mingit\`
- License: **GNU General Public License, version 2** (Git itself; the text is `tools\mingit\LICENSE.txt`), together with
  the licenses of the other programs and libraries inside MinGit: GNU coreutils, gawk, grep, the MSYS2 runtime and the
  OpenSSH client (GPL, LGPL, BSD), OpenSSL, curl, libssh2, zlib, zstd, PCRE2, libexpat, SQLite, brotli, nghttp2, ncurses
  and the GCC runtime libraries (permissive or LGPL/GPL-with-runtime-exception licenses), and the Git Credential Manager
  with Avalonia, SkiaSharp, HarfBuzzSharp and .NET libraries (MIT). Where a component ships its license text it is in
  `tools\mingit\usr\share\licenses\` or `tools\mingit\ucrt64\share\doc\`; the Git for Windows project documents the rest.
- Project: https://gitforwindows.org, https://github.com/git-for-windows/git
- Release: https://github.com/git-for-windows/git/releases/tag/v2.56.0.windows.4
  (asset `MinGit-2.56.0.4-64-bit.zip`, SHA-256 `e3bf78351fe777fba47ddee5950082f8a98bb0f02604fdc7ba3ee2cb68ffa877`)
- **Source code and written offer.** The complete corresponding source code of the Git for Windows version we ship is
  published by the Git for Windows project at
  https://github.com/git-for-windows/git/tree/v2.56.0.windows.4 (Git for Windows), https://github.com/git-for-windows/build-extra
  and https://github.com/msys2 (the MSYS2 packages). The upstream project also builds MinGit from those sources
  (see the `mingit` release script in `build-extra`). We have not changed any of it. In addition, in line with section 3(b)
  of the GNU GPL version 2: **for at least three years from the day you received this software we will give anyone, for a
  charge no more than our cost of physically distributing the source, a complete machine-readable copy of the corresponding
  source code of the MinGit programs we ship. Ask through https://trigami.dev.** You can also replace the bundled Git
  at any time: install your own Git for Windows, and Trigami will use that one instead.
- The GPL does not apply to Trigami's own code: Trigami starts `git.exe` as a separate program and does not link to it.

### ripgrep 15.2.0

- Location: `tools\ripgrep\` (`rg.exe`, plus `COPYING`, `LICENSE-MIT`, `UNLICENSE`)
- License: **MIT or Unlicense** (your choice; both texts ship next to `rg.exe`). Copyright (c) 2015 Andrew Gallant.
- Project: https://github.com/BurntSushi/ripgrep
- Release: https://github.com/BurntSushi/ripgrep/releases/tag/15.2.0
  (asset `ripgrep-15.2.0-x86_64-pc-windows-msvc.zip`, SHA-256 `71b2fef860abe467217a538ff31de02f5258807c0129f771846f87bd029aafc5`)

## 2. Inside `trigami.exe`

### Python and the build tool

| Component | Version | License | Notes |
| --- | --- | --- | --- |
| Python (interpreter, standard library, `python312.dll`) | 3.12.10 | PSF License Agreement (Python Software Foundation License Version 2) | https://docs.python.org/3/license.html, source https://www.python.org/downloads/source/ |
| Nuitka (compiler; its small onefile launcher is linked into the exe) | 4.3.1 | Apache-2.0 | https://nuitka.net, https://github.com/Nuitka/Nuitka |
| zstandard (compression of the onefile payload, in the launcher) | bundled with Nuitka | BSD-3-Clause | https://github.com/facebook/zstd |
| Microsoft Visual C++ runtime | current redistributable | Microsoft redistributable terms | linked by the compiler; https://learn.microsoft.com/cpp/windows/redistributing-visual-cpp-files |

### Python packages

| Package | Version | License | Copyright / project |
| --- | --- | --- | --- |
| anyio | 4.15.1 | MIT | Alex Gronholm. https://github.com/agronholm/anyio |
| bottle (used by pywebview) | 0.13.4 | MIT | Marcel Hellkamp. https://bottlepy.org |
| **certifi** | 2026.10.23 | **MPL-2.0** | Kenneth Reitz and contributors. https://github.com/certifi/python-certifi |
| cffi | 2.1.1 | MIT-0 (as declared by the package) | Armin Rigo, Maciej Fijalkowski. https://github.com/python-cffi/cffi |
| clr_loader (used by pythonnet) | 0.3.1 | MIT | Copyright (c) 2019-2026 Benedikt Reinartz. https://github.com/pythonnet/clr-loader |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause (we use it under Apache-2.0); wheels also contain OpenSSL (Apache-2.0) | The Python Cryptographic Authority and individual contributors. https://github.com/pyca/cryptography |
| h11 | 0.16.0 | MIT | Copyright (c) 2016 Nathaniel J. Smith and contributors. https://github.com/python-hyper/h11 |
| httpcore | 1.0.9 | BSD-3-Clause | Copyright (c) 2020, Encode OSS Ltd. https://github.com/encode/httpcore |
| httpx | 0.28.1 | BSD-3-Clause | Copyright (c) 2019, Encode OSS Ltd. https://github.com/encode/httpx |
| idna | 3.20 | BSD-3-Clause | Kim Davies and contributors. https://github.com/kjd/idna |
| ifaddr (used by zeroconf) | 0.2.0 | MIT | Copyright (c) 2014 Stefan C. Mueller. https://github.com/ifaddr/ifaddr |
| linkify-it-py | 2.2.0 | MIT | tsutsu3 and contributors. https://github.com/tsutsu3/linkify-it-py |
| lxml (used by python-docx and python-pptx) | 6.2.1 | BSD-3-Clause (bundles libxml2 and libxslt, MIT) | Copyright (c) lxml dependencies and contributors. https://lxml.de |
| markdown-it-py | 4.2.0 | MIT (and the markdown-it license) | Chris Sewell, Vitaly Puzrin, Alex Kocharin and contributors. https://github.com/executablebooks/markdown-it-py |
| mdit-py-plugins | 0.6.1 | MIT | Chris Sewell. https://github.com/executablebooks/mdit-py-plugins |
| mdurl | 0.1.2 | MIT | Copyright (c) 2015 Vitaly Puzrin, Alex Kocharin; (c) 2021 Taneli Hukkinen. https://github.com/executablebooks/mdurl |
| Pillow (used by python-pptx and for pictures in Office files) | 12.3.0 | MIT-CMU (HPND) | Copyright (c) Secret Labs AB, Fredrik Lundh, Jeffrey A. Clark and contributors. https://python-pillow.org |
| platformdirs (used by textual) | 4.13.6 | MIT | https://github.com/tox-dev/platformdirs |
| proxy_tools (used by pywebview) | 0.1.0 | MIT | Jonathan Tushman. https://github.com/jtushman/proxy_tools |
| pycparser (used by cffi) | 3.12 | BSD-3-Clause | Eli Bendersky. https://github.com/eliben/pycparser |
| Pygments | 2.21.0 | BSD-2-Clause | Copyright (c) 2006-2022 by the respective authors (see its AUTHORS file). https://pygments.org |
| pypdfium2 (draws the pages of PDF files for `view_document`; contains the PDFium library, `pdfium.dll`) | 5.15.2 | Apache-2.0 OR BSD-3-Clause (the binding); PDFium is BSD-3-Clause / Apache-2.0, and the PDFium build also contains FreeType, ICU, libjpeg-turbo, libpng, zlib, OpenJPEG, LittleCMS, HarfBuzz and others under their own permissive licenses (listed in the package's `BUILD_LICENSES` folder) | Copyright (c) pypdfium2-team and the PDFium Authors. https://github.com/pypdfium2-team/pypdfium2, https://pdfium.googlesource.com/pdfium/ |
| python-docx (`make_document`: Word files) | 1.2.0 | MIT | Copyright (c) 2013 Steve Canny. https://github.com/python-openxml/python-docx |
| python-pptx (`make_slides`: PowerPoint files) | 1.0.2 | MIT | Copyright (c) 2013 Steve Canny. https://github.com/scanny/python-pptx |
| pythonnet | 3.2.1 | MIT | The Contributors of the Python.NET Project. https://github.com/pythonnet/pythonnet |
| pywebview (the Trigami window) | 6.2.1 | BSD-3-Clause | Copyright (c) 2014-2017, Roman Sirokov. https://github.com/r0x0r/pywebview |
| Rich | 15.0.0 | MIT | Copyright (c) 2020 Will McGugan. https://github.com/Textualize/rich |
| spake2 | 0.9 | MIT | Copyright (c) 2015 Brian Warner. https://github.com/warner/python-spake2 |
| Textual | 8.2.8 | MIT | Copyright (c) 2021 Will McGugan. https://github.com/Textualize/textual |
| XlsxWriter (`make_spreadsheet`: Excel files) | 3.3.5 | BSD-2-Clause | Copyright (c) 2013-2026, John McNamara. https://github.com/jmcnamara/XlsxWriter |
| typing_extensions | 4.16.0 | PSF-2.0 | https://github.com/python/typing_extensions |
| **zeroconf** | 0.151.5 | **LGPL-2.1-or-later** | The python-zeroconf authors (Jakub Stasiak, Paul Scott-Murphy, William McBrine and others). https://github.com/python-zeroconf/python-zeroconf |

### Files that ship with the program

| File | License | Notes |
| --- | --- | --- |
| Inter (Regular, Medium, SemiBold) | SIL Open Font License 1.1 | Copyright (c) 2016 The Inter Project Authors. https://github.com/rsms/inter. Unmodified web builds. |
| JetBrains Mono (Regular, SemiBold) | SIL Open Font License 1.1 | Copyright 2020 The JetBrains Mono Project Authors. https://github.com/JetBrains/JetBrainsMono. Unmodified web builds. |
| `trigami/ui/_qrcodegen.py` (QR Code generator library, Python) | MIT | Copyright (c) Project Nayuki. https://www.nayuki.io/page/qr-code-generator-library. Vendored; its license header is kept at the top of the file. |

The full OFL 1.1 text for both font families, with the file hashes, is in `trigami/ui/static/fonts/NOTICE.md`
(inside the program's data files).

## 3. Notes on the copyleft and file-based licenses

### zeroconf (LGPL-2.1-or-later)

Trigami uses zeroconf only for the optional feature that finds another computer on your network (Share). It is an
unmodified copy of the library from PyPI.

- Source code: https://github.com/python-zeroconf/python-zeroconf (version 0.151.5 is tag `0.151.5`), or the source
  distribution on https://pypi.org/project/zeroconf/0.151.5/.
- Your right to replace it: the LGPL lets you use a different version of the library. `trigami.exe` is built from
  Trigami's own source, which is public under the MIT license, together with unmodified libraries. To use a changed or
  newer zeroconf, rebuild from source: install Trigami's requirements with your zeroconf version in the Python
  environment and run `python packaging/build.py` (see `docs/PACKAGING.md`), or run Trigami from source
  (`pip install .[share]`) instead of the packaged program. If you need help relinking, ask through https://trigami.dev.
- The full license text is at https://www.gnu.org/licenses/old-licenses/lgpl-2.1.html.

### certifi (MPL-2.0)

certifi is the Mozilla CA certificate bundle (`cacert.pem`) with a small Python module. It is unmodified.

- Source code: https://github.com/certifi/python-certifi (version 2026.10.23), https://pypi.org/project/certifi/2026.10.23/
- The Mozilla Public License 2.0 applies to certifi's files only. Its full text is at https://www.mozilla.org/MPL/2.0/.
  The certificate data is derived from https://curl.se/docs/caextract.html.

### MinGit (GPL-2.0)

See section 1.

### Apache-2.0 components

The Apache License 2.0 text is reproduced in the appendix at the end of this file. It covers cryptography (when used under
Apache-2.0), OpenSSL inside the cryptography wheel and Nuitka's launcher.

## 4. Short license texts

The MIT, BSD and PSF licenses below are the standard texts. The copyright holders are the ones named per package in
the tables above.

### MIT License (anyio, bottle, clr_loader, h11, ifaddr, linkify-it-py, markdown-it-py, mdit-py-plugins, mdurl, platformdirs, proxy_tools, pythonnet, Rich, spake2, Textual, ripgrep, the QR code generator, and the MIT parts of MinGit)

```text
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation the
rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit
persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the
Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE
WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR
COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR
OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

### BSD 3-Clause License (httpcore, httpx, idna, pycparser, pywebview, and zstd)

```text
Redistribution and use in source and binary forms, with or without modification, are permitted provided that the
following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this list of conditions and the following
   disclaimer.
2. Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the following
   disclaimer in the documentation and/or other materials provided with the distribution.
3. Neither the name of the copyright holder nor the names of its contributors may be used to endorse or promote products
   derived from this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES,
INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES;
LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE,
EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

### BSD 2-Clause License (Pygments)

```text
Redistribution and use in source and binary forms, with or without modification, are permitted provided that the
following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this list of conditions and the following
   disclaimer.
2. Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the following
   disclaimer in the documentation and/or other materials provided with the distribution.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES,
INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES;
LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE,
EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

### Python Software Foundation License (Python, typing_extensions)

The PSF License Agreement for Python 3.12 is at https://docs.python.org/3/license.html#psf-license. Python is
Copyright (c) 2001 Python Software Foundation; All Rights Reserved.

### Unlicense (ripgrep, alternative to MIT)

ripgrep's `UNLICENSE` file ships next to `rg.exe`; its text is also at https://unlicense.org.

---

## Appendix: Apache License 2.0

Reproduced from the cryptography package (`LICENSE.APACHE`).

```text

                                 Apache License
                           Version 2.0, January 2004
                        https://www.apache.org/licenses/

   TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION

   1. Definitions.

      "License" shall mean the terms and conditions for use, reproduction,
      and distribution as defined by Sections 1 through 9 of this document.

      "Licensor" shall mean the copyright owner or entity authorized by
      the copyright owner that is granting the License.

      "Legal Entity" shall mean the union of the acting entity and all
      other entities that control, are controlled by, or are under common
      control with that entity. For the purposes of this definition,
      "control" means (i) the power, direct or indirect, to cause the
      direction or management of such entity, whether by contract or
      otherwise, or (ii) ownership of fifty percent (50%) or more of the
      outstanding shares, or (iii) beneficial ownership of such entity.

      "You" (or "Your") shall mean an individual or Legal Entity
      exercising permissions granted by this License.

      "Source" form shall mean the preferred form for making modifications,
      including but not limited to software source code, documentation
      source, and configuration files.

      "Object" form shall mean any form resulting from mechanical
      transformation or translation of a Source form, including but
      not limited to compiled object code, generated documentation,
      and conversions to other media types.

      "Work" shall mean the work of authorship, whether in Source or
      Object form, made available under the License, as indicated by a
      copyright notice that is included in or attached to the work
      (an example is provided in the Appendix below).

      "Derivative Works" shall mean any work, whether in Source or Object
      form, that is based on (or derived from) the Work and for which the
      editorial revisions, annotations, elaborations, or other modifications
      represent, as a whole, an original work of authorship. For the purposes
      of this License, Derivative Works shall not include works that remain
      separable from, or merely link (or bind by name) to the interfaces of,
      the Work and Derivative Works thereof.

      "Contribution" shall mean any work of authorship, including
      the original version of the Work and any modifications or additions
      to that Work or Derivative Works thereof, that is intentionally
      submitted to Licensor for inclusion in the Work by the copyright owner
      or by an individual or Legal Entity authorized to submit on behalf of
      the copyright owner. For the purposes of this definition, "submitted"
      means any form of electronic, verbal, or written communication sent
      to the Licensor or its representatives, including but not limited to
      communication on electronic mailing lists, source code control systems,
      and issue tracking systems that are managed by, or on behalf of, the
      Licensor for the purpose of discussing and improving the Work, but
      excluding communication that is conspicuously marked or otherwise
      designated in writing by the copyright owner as "Not a Contribution."

      "Contributor" shall mean Licensor and any individual or Legal Entity
      on behalf of whom a Contribution has been received by Licensor and
      subsequently incorporated within the Work.

   2. Grant of Copyright License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      copyright license to reproduce, prepare Derivative Works of,
      publicly display, publicly perform, sublicense, and distribute the
      Work and such Derivative Works in Source or Object form.

   3. Grant of Patent License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      (except as stated in this section) patent license to make, have made,
      use, offer to sell, sell, import, and otherwise transfer the Work,
      where such license applies only to those patent claims licensable
      by such Contributor that are necessarily infringed by their
      Contribution(s) alone or by combination of their Contribution(s)
      with the Work to which such Contribution(s) was submitted. If You
      institute patent litigation against any entity (including a
      cross-claim or counterclaim in a lawsuit) alleging that the Work
      or a Contribution incorporated within the Work constitutes direct
      or contributory patent infringement, then any patent licenses
      granted to You under this License for that Work shall terminate
      as of the date such litigation is filed.

   4. Redistribution. You may reproduce and distribute copies of the
      Work or Derivative Works thereof in any medium, with or without
      modifications, and in Source or Object form, provided that You
      meet the following conditions:

      (a) You must give any other recipients of the Work or
          Derivative Works a copy of this License; and

      (b) You must cause any modified files to carry prominent notices
          stating that You changed the files; and

      (c) You must retain, in the Source form of any Derivative Works
          that You distribute, all copyright, patent, trademark, and
          attribution notices from the Source form of the Work,
          excluding those notices that do not pertain to any part of
          the Derivative Works; and

      (d) If the Work includes a "NOTICE" text file as part of its
          distribution, then any Derivative Works that You distribute must
          include a readable copy of the attribution notices contained
          within such NOTICE file, excluding those notices that do not
          pertain to any part of the Derivative Works, in at least one
          of the following places: within a NOTICE text file distributed
          as part of the Derivative Works; within the Source form or
          documentation, if provided along with the Derivative Works; or,
          within a display generated by the Derivative Works, if and
          wherever such third-party notices normally appear. The contents
          of the NOTICE file are for informational purposes only and
          do not modify the License. You may add Your own attribution
          notices within Derivative Works that You distribute, alongside
          or as an addendum to the NOTICE text from the Work, provided
          that such additional attribution notices cannot be construed
          as modifying the License.

      You may add Your own copyright statement to Your modifications and
      may provide additional or different license terms and conditions
      for use, reproduction, or distribution of Your modifications, or
      for any such Derivative Works as a whole, provided Your use,
      reproduction, and distribution of the Work otherwise complies with
      the conditions stated in this License.

   5. Submission of Contributions. Unless You explicitly state otherwise,
      any Contribution intentionally submitted for inclusion in the Work
      by You to the Licensor shall be under the terms and conditions of
      this License, without any additional terms or conditions.
      Notwithstanding the above, nothing herein shall supersede or modify
      the terms of any separate license agreement you may have executed
      with Licensor regarding such Contributions.

   6. Trademarks. This License does not grant permission to use the trade
      names, trademarks, service marks, or product names of the Licensor,
      except as required for reasonable and customary use in describing the
      origin of the Work and reproducing the content of the NOTICE file.

   7. Disclaimer of Warranty. Unless required by applicable law or
      agreed to in writing, Licensor provides the Work (and each
      Contributor provides its Contributions) on an "AS IS" BASIS,
      WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or
      implied, including, without limitation, any warranties or conditions
      of TITLE, NON-INFRINGEMENT, MERCHANTABILITY, or FITNESS FOR A
      PARTICULAR PURPOSE. You are solely responsible for determining the
      appropriateness of using or redistributing the Work and assume any
      risks associated with Your exercise of permissions under this License.

   8. Limitation of Liability. In no event and under no legal theory,
      whether in tort (including negligence), contract, or otherwise,
      unless required by applicable law (such as deliberate and grossly
      negligent acts) or agreed to in writing, shall any Contributor be
      liable to You for damages, including any direct, indirect, special,
      incidental, or consequential damages of any character arising as a
      result of this License or out of the use or inability to use the
      Work (including but not limited to damages for loss of goodwill,
      work stoppage, computer failure or malfunction, or any and all
      other commercial damages or losses), even if such Contributor
      has been advised of the possibility of such damages.

   9. Accepting Warranty or Additional Liability. While redistributing
      the Work or Derivative Works thereof, You may choose to offer,
      and charge a fee for, acceptance of support, warranty, indemnity,
      or other liability obligations and/or rights consistent with this
      License. However, in accepting such obligations, You may act only
      on Your own behalf and on Your sole responsibility, not on behalf
      of any other Contributor, and only if You agree to indemnify,
      defend, and hold each Contributor harmless for any liability
      incurred by, or claims asserted against, such Contributor by reason
      of your accepting any such warranty or additional liability.

   END OF TERMS AND CONDITIONS

   APPENDIX: How to apply the Apache License to your work.

      To apply the Apache License to your work, attach the following
      boilerplate notice, with the fields enclosed by brackets "[]"
      replaced with your own identifying information. (Don't include
      the brackets!)  The text should be enclosed in the appropriate
      comment syntax for the file format. We also recommend that a
      file or class name and description of purpose be included on the
      same "printed page" as the copyright notice for easier
      identification within third-party archives.

   Copyright [yyyy] [name of copyright owner]

   Licensed under the Apache License, Version 2.0 (the "License");
   you may not use this file except in compliance with the License.
   You may obtain a copy of the License at

       https://www.apache.org/licenses/LICENSE-2.0

   Unless required by applicable law or agreed to in writing, software
   distributed under the License is distributed on an "AS IS" BASIS,
   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
   See the License for the specific language governing permissions and
   limitations under the License.

```
