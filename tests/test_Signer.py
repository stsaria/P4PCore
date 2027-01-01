import pytest
from P4PCore.common.model.Signer import Signer


class TestEd25519Signer:
    @pytest.mark.asyncio
    async def testSign(self):
        signer = Signer()
        data = b"test data"
        sig = await signer.sign(data)
        assert isinstance(sig, bytes)
        assert len(sig) == 3309

    @pytest.mark.asyncio
    async def testSignDifferentData(self):
        signer = Signer()
        sig1 = await signer.sign(b"data1")
        sig2 = await signer.sign(b"data2")
        assert sig1 != sig2

    @pytest.mark.asyncio
    async def testPublicKey(self):
        signer = Signer()
        pubKey = signer.publicKey
        assert pubKey is not None

    @pytest.mark.asyncio
    async def testRestoreFromSeed(self):
        seed = b"\x01" * 32
        signer = Signer(seed)
        restoredSigner = Signer(seed)

        assert signer.publicKey.publicKeyBytes == restoredSigner.publicKey.publicKeyBytes

    @pytest.mark.asyncio
    async def testVerifyValidSignature(self):
        signer = Signer()
        data = b"test data"
        sig = await signer.sign(data)
        pubKey = signer.publicKey
        assert await pubKey.verify(sig, data)

    @pytest.mark.asyncio
    async def testVerifyInvalidSignature(self):
        signer = Signer()
        data = b"test data"
        sig = await signer.sign(data)
        pubKey = signer.publicKey
        assert not await pubKey.verify(sig, b"wrong data")