"""Two black 128x128 H.264 frames, without encoder metadata or user media.

A fixed baseline probe avoids an encoder subprocess and tests NVDEC admission,
not just CUDA initialization. Success does not promise every source format.
"""
from base64 import b64decode

H264_SAMPLE = b64decode(
    'AAAAAWdkAAus2UIEbARAAAADAEAAAAwDxQplgAAAAAFo6+PLIsAAAAFliIQAL//+9q78yyt0fpUuHVl7s1Hy6E2hRfC3AenxdzpXwxAAAHOAxpx8A4EAAAABQZohbEK//jhAFpA='
)
