import asyncio

from P4PCore.common.model.HashableMLDSA65PublicKey import HashableMLDSA65PublicKey
from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PrivateKey

class Signer:
    """
    Sign data with an ML-DSA-65 private key and expose the corresponding public key.
    """
    def __init__(self, mlDsa65PrivateKeyBytes:bytes | None = None):
        """
        Initialize the signer with an existing private key or generate a new one.
        :param mlDsa65PrivateKeyBytes: The raw 32-byte ML-DSA-65 private key seed, or None to generate a new key.
        """
        self._privateKey:MLDSA65PrivateKey = (
            MLDSA65PrivateKey.generate()
            if mlDsa65PrivateKeyBytes is None
            else MLDSA65PrivateKey.from_seed_bytes(mlDsa65PrivateKeyBytes)
        )
    async def sign(self, data:bytes) -> bytes:
        """
        Sign the given data using the ML-DSA-65 private key.
        :param data: The data to sign.
        :return: The raw signature bytes.
        """
        return await asyncio.to_thread(self._privateKey.sign, data)

    @property
    def publicKey(self) -> HashableMLDSA65PublicKey:
        """
        Get the public key corresponding to the private key.
        :return: A hashable representation of the public key.
        """
        return HashableMLDSA65PublicKey(self._privateKey.public_key().public_bytes_raw())