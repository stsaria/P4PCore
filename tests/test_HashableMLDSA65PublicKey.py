import pytest

from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PrivateKey

from P4PCore.common.model.HashableMLDSA65PublicKey import HashableMLDSA65PublicKey


def _makePublicKey(seed:bytes) -> HashableMLDSA65PublicKey:
    privateKey = MLDSA65PrivateKey.from_seed_bytes(seed)
    return HashableMLDSA65PublicKey(privateKey.public_key().public_bytes_raw())


class TestHashableMLDSA65PublicKey:
    def testPublicKeyBytes(self):
        publicKey = _makePublicKey(b"\x01" * 32)

        assert len(publicKey.publicKeyBytes) == 1952

    def testEqualityAndHash(self):
        first = _makePublicKey(b"\x02" * 32)
        second = _makePublicKey(b"\x02" * 32)

        assert first == second
        assert hash(first) == hash(second)

    def testInequality(self):
        first = _makePublicKey(b"\x03" * 32)
        second = _makePublicKey(b"\x04" * 32)

        assert first != second

    @pytest.mark.asyncio
    async def testVerifyValidSignature(self):
        privateKey = MLDSA65PrivateKey.from_seed_bytes(b"\x05" * 32)
        publicKey = HashableMLDSA65PublicKey(
            privateKey.public_key().public_bytes_raw()
        )
        data = b"test data"

        assert await publicKey.verify(privateKey.sign(data), data)

    @pytest.mark.asyncio
    async def testVerifyInvalidSignature(self):
        privateKey = MLDSA65PrivateKey.from_seed_bytes(b"\x06" * 32)
        publicKey = HashableMLDSA65PublicKey(
            privateKey.public_key().public_bytes_raw()
        )

        assert not await publicKey.verify(privateKey.sign(b"data"), b"wrong data")

    @pytest.mark.asyncio
    async def testVerifyUsesThreadPool(self, monkeypatch):
        publicKey = _makePublicKey(b"\x07" * 32)
        called = False

        async def fakeToThread(func, *args):
            nonlocal called
            called = True
            return func(*args)

        monkeypatch.setattr(
            "P4PCore.common.model.HashableMLDSA65PublicKey.asyncio.to_thread",
            fakeToThread,
        )

        privateKey = MLDSA65PrivateKey.from_seed_bytes(b"\x07" * 32)
        data = b"thread test"

        assert await publicKey.verify(privateKey.sign(data), data)
        assert called
