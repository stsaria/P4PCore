from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey, X25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.mlkem import MLKEM768PublicKey, MLKEM768PrivateKey

from P4PCore.core.protocol.Protocol import SecurePacketElementSize

_X25519_SIZE = 32

class HybridKEM:
    """
    Hybrid key encapsulation combining X25519 and ML-KEM-768.

    The public key bytes are the X25519 public key followed by the
    ML-KEM-768 public key. The ciphertext is the sender's X25519 public
    key followed by the ML-KEM-768 ciphertext. The shared secret is the
    X25519 shared secret followed by the ML-KEM-768 shared secret, so the
    session stays secure as long as either of the two holds.

    One instance is single-use: after encapsulate or decapsulate the
    private keys are discarded and the instance cannot be used again.
    """
    def __init__(self) -> None:
        """
        Generate fresh X25519 and ML-KEM-768 key pairs.
        """
        self._x25519PrivateKey:X25519PrivateKey | None = X25519PrivateKey.generate()
        self._mlKem768PrivateKey:MLKEM768PrivateKey | None = MLKEM768PrivateKey.generate()
        self._publicKeyBytes:bytes = (
            self._x25519PrivateKey.public_key().public_bytes_raw()
            + self._mlKem768PrivateKey.public_key().public_bytes_raw()
        )

    @property
    def publicKeyBytes(self) -> bytes:
        """
        The raw public key bytes: X25519 public key + ML-KEM-768 public key.
        Still available after the private keys have been discarded.
        """
        return self._publicKeyBytes

    def _discardPrivateKeys(self) -> None:
        self._x25519PrivateKey = None
        self._mlKem768PrivateKey = None

    def encapsulate(self, otherPartyPublicKeyBytes:bytes) -> tuple[bytes, bytes]:
        """
        Encapsulate a shared secret against the other party's public key.

        :param otherPartyPublicKeyBytes: The other party's public key bytes,
            as returned by their publicKeyBytes.
        :return: A tuple of the ciphertext to send to the other party and
            the shared secret.
        :raises ValueError: If the public key bytes have the wrong length,
            or the X25519 public key is a low-order point.
        :raises Exception: If this instance has already been used.
        """
        if self._x25519PrivateKey is None:
            raise Exception("HybridKEM instance has already been used.")
        if len(otherPartyPublicKeyBytes) != SecurePacketElementSize.HYBRID_KEM_PUBLIC_KEY:
            raise ValueError("otherPartyPublicKeyBytes == SecurePacketElementSize.HYBRID_KEM_PUBLIC_KEY")

        otherPartyX25519PublicKey = X25519PublicKey.from_public_bytes(
            otherPartyPublicKeyBytes[:_X25519_SIZE]
        )
        otherPartyMlKem768PublicKey = MLKEM768PublicKey.from_public_bytes(
            otherPartyPublicKeyBytes[_X25519_SIZE:]
        )
                
        sharedSecretFromX25519 = self._x25519PrivateKey.exchange(otherPartyX25519PublicKey)
        sharedSecretFromMlKem768, mlKem768CipherText = otherPartyMlKem768PublicKey.encapsulate()

        cipherText = (
            self._x25519PrivateKey.public_key().public_bytes_raw() + mlKem768CipherText
        )
        self._discardPrivateKeys()
        return cipherText, sharedSecretFromX25519 + sharedSecretFromMlKem768

    def decapsulate(self, cipherText:bytes) -> bytes:
        """
        Recover the shared secret f
        :param cipherText: The ciphertext received from the other party,
            as returned by their enrom a ciphertext made for this instance.

        :param cipherText: The ciphertext received from the other party,
            as returned by their encapsulate.
        :return: The shared secret, identical to the one encapsulate returned
            on the other side.
        :raises ValueError: If the ciphertext has the wrong length, or the
            X25519 public key in it is a low-order point.
        :raises Exception: If this instance has already been used.
        """
        if self._x25519PrivateKey is None or self._mlKem768PrivateKey is None:
            raise Exception("HybridKEM instance has already been used.")
        if len(cipherText) != SecurePacketElementSize.HYBRID_KEM_CIPHERTEXT:
            raise ValueError(
                f"cipherText must be {SecurePacketElementSize.HYBRID_KEM_CIPHERTEXT} bytes, "
                f"got {len(cipherText)}"
            )

        otherPartyX25519PublicKey = X25519PublicKey.from_public_bytes(
            cipherText[:_X25519_SIZE]
        )
        mlKem768CipherText = cipherText[_X25519_SIZE:]

        sharedSecretFromX25519 = self._x25519PrivateKey.exchange(otherPartyX25519PublicKey)
        sharedSecretFromMlKem768 = self._mlKem768PrivateKey.decapsulate(mlKem768CipherText)

        self._discardPrivateKeys()
        return sharedSecretFromX25519 + sharedSecretFromMlKem768
