import asyncio
from collections.abc import Hashable

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PublicKey


class HashableMLDSA65PublicKey(Hashable):
    """
    Wrap an MLDSA65 public key with hash/equality support and asynchronous verification.
    """

    def __init__(self, publicKeyBytes:bytes):
        self._publicKey = MLDSA65PublicKey.from_public_bytes(publicKeyBytes)

    @property
    def publicKeyBytes(self) -> bytes:
        return self._publicKey.public_bytes_raw()

    async def verify(self, signed:bytes, data:bytes) -> bool:
        try:
            await asyncio.to_thread(self._publicKey.verify, signed, data)
            return True
        except InvalidSignature:
            return False

    def __hash__(self) -> int:
        return hash(self.publicKeyBytes)

    def __eq__(self, obj) -> bool:
        if not isinstance(obj, HashableMLDSA65PublicKey):
            return NotImplemented
        return self.publicKeyBytes == obj.publicKeyBytes
