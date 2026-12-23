"""Only hardware-specific evidence can authorize a CPU retry."""
import pytest
from ab_monitor.playback.hardware_errors import hardware_failure


@pytest.mark.parametrize(('log', 'reason'), [
    ('Cannot load libcuda.so.1', 'driver_unavailable'),
    ('cuInit failed: CUDA_ERROR_NO_DEVICE', 'device_lost'),
    ('cuvidCreateDecoder failed: CUDA_ERROR_OUT_OF_MEMORY', 'capacity'),
    ('[h264] Hardware does not support image size 1920x1080', 'unsupported_format'),
    ('[h264] Hardware accelerator failed to decode picture', 'decode_failed'),
    ('[h264] Hardware is lacking required capabilities', 'unsupported_format'),
    ('[hevc] Video width 9000 not within range from 48 to 8192', 'unsupported_format'),
    ('[hevc] Video height 9000 not within range from 16 to 8192', 'unsupported_format'),
    ('[hevc] Video macroblock count 100000 exceeds maximum of 65536', 'unsupported_format'),
    ('Failed loading nvcuvid.', 'driver_unavailable'),
    ('[swscaler] Unsupported input (Operation not supported): fmt:nv12 csp:gbr prim:reserved trc:reserved', 'unsupported_format'),
])
def test_gpu_specific_errors_are_classified(log, reason):
    assert hardware_failure(log) == reason


@pytest.mark.parametrize('log', ['Permission denied: /media/source.mkv', 'No space left on device',
    'Invalid data found when processing input', 'Error opening output file', 'user cancellation', ''])
def test_generic_media_storage_and_cancel_errors_do_not_authorize_hardware_retry(log):
    assert hardware_failure(log) is None
