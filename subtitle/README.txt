CineKM 실시간 자막 서버
==================

집의 NAS나 PC에서 돌면서, TV의 CineKM이 보고 있는 한국 영상의 자막을 만들어 보내 줍니다.
무료이고 가입이 없습니다. 영상의 소리는 이 서버 안에서만 다루고 밖으로 보내지 않습니다.
설치하는 방법: https://kmfly.github.io/subtitle/

NAS는 인텔·AMD 64비트 CPU에 비어 있는 메모리가 2GB 이상이면 됩니다.
2013년에 나온 2코어 i3-4130T처럼 느린 NAS는 첫 자막까지 40초쯤, 다른 자리로 옮기면 1분쯤 걸립니다.
NVIDIA 그래픽카드가 있는 윈도우 PC는 몇 초면 나옵니다. ARM CPU는 아직 확인하지 못했습니다.
시놀로지가 아니어도 도커가 되는 NAS면 쓸 수 있습니다. (직접 확인하지는 못했습니다)

새 버전으로 바꾸기
  NAS: 프로젝트를 중지했다가 다시 실행합니다. 켤 때마다 새 버전을 저절로 받습니다.
  PC : 설치 파일을 다시 받아 실행하고 [업데이트]를 누릅니다. 저절로 바뀌지는 않습니다.

실시간 생성 자막은 오역이 있을 수 있습니다.
본인이 정당하게 가진 영상을 개인적으로 볼 때만 쓰세요. 만든 자막을 올리거나 나누지 마세요.


라이선스
--------
plexkm_subtitle.py 와 설치 파일은 MIT 라이선스입니다. (CineKM, https://github.com/kmfly/Plexkm.KM)


가져다 쓴 것
------------
SubWyrhta  ·  착한유령(good-ghost)  ·  MIT
  https://github.com/good-ghost/SubWyrhta
  없는 말을 지어낸 문구를 거르는 방법과 한국어 문구를 가져왔습니다.
  (src/postprocess/noise_filter.py → plexkm_subtitle.py). 라이선스 전문은 맨 아래에 있습니다.


설치할 때 받는 것
-----------------
아래 것들은 이 파일에 들어 있지 않습니다. 설치할 때 각자의 공식 자리(python.org, pypi.org,
huggingface.co)에서 받고, 라이선스 글도 받은 폴더 안에 그대로 있습니다.

말을 알아듣는 모델
  Whisper large-v3-turbo      OpenAI       MIT     https://huggingface.co/openai/whisper-large-v3-turbo
  위 모델을 작게 바꾼 것       Zoont        MIT     https://huggingface.co/Zoont/faster-whisper-large-v3-turbo-int8-ct2

알아듣는 프로그램
  faster-whisper              SYSTRAN      MIT     https://github.com/SYSTRAN/faster-whisper
  CTranslate2                 OpenNMT      MIT     https://github.com/OpenNMT/CTranslate2
  Silero VAD                  Silero Team  MIT     https://github.com/snakers4/silero-vad
    말소리가 있는 곳을 찾습니다. faster-whisper 안에 들어 있습니다.

소리를 읽는 것
  PyAV                                     BSD-3-Clause   https://github.com/PyAV-Org/PyAV
  FFmpeg                                   LGPL-3.0       https://ffmpeg.org
    PyAV 안에 들어 있습니다. 같이 들어 있는 x264, x265 는 GPL-2.0 이고 이 서버는 쓰지 않습니다.

그 밖에
  Python                                   PSF-2.0
  ONNX Runtime, PyYAML, anyio, filelock, h11, truststore          MIT
  NumPy, protobuf, click, colorama, fsspec, httpcore2, httpx2, idna   BSD
  tokenizers, huggingface_hub, hf-xet, flatbuffers, packaging     Apache-2.0
  tqdm                                     MPL-2.0, MIT
  typing_extensions                        PSF-2.0

NVIDIA 그래픽카드가 있는 Windows PC에서만
  cuBLAS, cuDNN, NVRTC        NVIDIA       NVIDIA 사용 조건
Windows PC에서만
  Visual C++ 런타임            Microsoft    Microsoft 사용 조건


SubWyrhta 라이선스 전문
-----------------------
MIT License

Copyright (c) 2026 good-ghost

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
