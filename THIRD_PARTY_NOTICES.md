# Third-party notices

This product contains code that is adapted from the projects below. Each project keeps its own
license. The license texts are copied from the upstream repositories without change.

## hantek6254bd-mac

* Source: https://github.com/ftjn740/hantek6254bd-mac
* Commit used as reference: f5476978b003fc082078b72438d61d612e4c974b (2026-11-26)
* License: MIT
* Adapted in: `src/hantek6254/usb/transport.py` (from `usb_transport.py`),
  `src/hantek6254/device/timing.py`, `src/hantek6254/device/scope.py`, and
  `src/hantek6254/device/calibration.py` (from `bench_driver.py`), and the record file
  format of `src/hantek6254/analysis/records.py` (from `waveform.py`).

```
MIT License

Copyright (c) 2026 Michael Rong

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## libhantek6xx4

* Source: https://github.com/pvachon/libhantek6xx4
* Commit used as reference: 8a036d71e1ac4f40683b17b6cb5a2178c510f476 (2023-05-05)
* License: BSD-2-Clause. The text is in the "License" section of the upstream `README.md`.
* Adapted in: `src/hantek6254/usb/transport.py`, through `usb_transport.py` of
  hantek6254bd-mac, which is adapted from libhantek6xx4.

```
Copyright 2019 Phil Vachon <phil@security-embedded.com>

Redistribution and use in source and binary forms, with or without modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the following disclaimer in the documentation and/or other materials provided with the distribution.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```
