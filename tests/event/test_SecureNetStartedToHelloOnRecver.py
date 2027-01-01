import pytest
from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PrivateKey

from P4PCore.core.event.SecureNetStartedToHelloOnRecver import SecureNetStartedToHelloOnRecver


class TestSecureNetStartedToHelloOnRecver:
    def testHelloVolumeRejectsNonPositiveValues(self):
        publicKey = MLDSA65PrivateKey.generate().public_key()
        event = SecureNetStartedToHelloOnRecver(("127.0.0.1", 1), publicKey)

        with pytest.raises(ValueError, match="helloVolume > 0"):
            event.helloVolume = 0

        assert event.helloVolume == 5

    def testHelloVolumeAcceptsPositiveValues(self):
        publicKey = MLDSA65PrivateKey.generate().public_key()
        event = SecureNetStartedToHelloOnRecver(("127.0.0.1", 1), publicKey)

        event.helloVolume = 3

        assert event.helloVolume == 3
