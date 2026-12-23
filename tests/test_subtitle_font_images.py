"""Both supported Docker build entry points must retain real CJK rendering."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('name', ['Dockerfile', 'deploy/docker/Dockerfile'])
def test_runtime_images_install_cjk_and_execute_real_glyph_gate(name):
    source = (ROOT / name).read_text()
    runtime = source.rsplit('FROM ', 1)[-1]
    assert 'fontconfig fonts-noto-cjk' in runtime
    assert "fc-match -f '%{family}' ':lang=zh-cn'" in runtime
    assert 'COPY tools/check_subtitle_font_runtime.py /usr/local/bin/aniplayer-check-subtitle-fonts.py' in runtime
    # A Docker RUN may chain required commands with &&. Only count an
    # unconditional gate in the runtime stage before the backend copy.
    commands = runtime.replace("\\\n", " ").splitlines()
    before_backend = commands[:next(i for i, line in enumerate(commands) if line.startswith("COPY backend"))]
    gate = "python /usr/local/bin/aniplayer-check-subtitle-fonts.py"
    assert any(
        re.fullmatch(r"RUN\s+(?:[^|;&]+&&\s*)*" + re.escape(gate) + r"\s*", line)
        for line in before_backend
    )
