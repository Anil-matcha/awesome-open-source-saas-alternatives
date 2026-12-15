import struct
import wave

import pytest

from openskydive.audio.sources import read_wav


@pytest.mark.parametrize("channels", [1, 2])
def test_read_wav_rejects_missing_pcm_bytes(tmp_path, channels):
    path = tmp_path / "truncated.wav"
    with wave.open(str(path), "wb") as audio:
        audio.setparams((channels, 2, 16_000, 0, "NONE", "not compressed"))
        audio.writeframes(struct.pack("<h", 300) * channels * 2)

    path.write_bytes(path.read_bytes()[:-2])
    with pytest.raises(ValueError, match="truncated PCM WAV"):
        read_wav(path)
