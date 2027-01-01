import os
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.exceptions import InvalidTag

from P4PCore.core.protocol.Protocol import *
from P4PCore.core.model.HybridKEM import HybridKEM

_CHACHA20_POLY1305_NONCE_SIZE = 12

class EncrypterOverflowException(OverflowError):
    """
    Raised when a sequence number exceeds the configured limit.

    The sequence number is a uint64 on the wire, so with the default limit
    this is practically unreachable. It exists so that callers can detect
    the overflow and re-establish the session instead of reusing a nonce.
    """
    def __init__(self, sequenceWhenOverflowed:int, originalData:bytes):
        """
        Initialize the overflow exception.

        :param sequenceWhenOverflowed: The sequence number that exceeded the limit.
        :param originalData: The plaintext (on encrypt) or decrypted data
            (on decrypt) that was being processed when the overflow happened.
        """
        self._sequenceWhenOverflowed = sequenceWhenOverflowed
        self._originalData = originalData
        super().__init__(f"Sequence number already have hit {self._sequenceWhenOverflowed} max")
    @property
    def seqWhenOverflowed(self) -> int:
        """
        The sequence number that exceeded the limit.
        """
        return self._sequenceWhenOverflowed
    @property
    def originalData(self) -> bytes:
        """
        The data that was being processed when the overflow happened.
        """
        return self._originalData

class Encrypter:
    """
    Encrypt and decrypt data for one peer session.

    The shared secret comes from the X25519+ML-KEM-768 hybrid KEM, the
    session key is derived from it with HKDF-SHA256, and packets are
    encrypted with ChaCha20-Poly1305. Each direction has its own nonce
    space, separated by the first nonce byte, and sequence numbers are
    tracked with a sliding window to reject replays.

    This is the common base class. Use EncrypterOnFirstNode on the side
    that initiates the hello exchange and EncrypterOnSecondNode on the
    side that responds to it.
    """
    def __init__(self, amIFirstNodeToHello:bool, encryptSeqWindowSize:int, encryptSeqLimits:int = MAX_SEQ_OF_SECURE_NET):
        """
        Initialize the encrypter with hello-order and sequence-window settings.
        :param amIFirstNodeToHello: True when this node initiates the hello exchange, otherwise False.
        :param encryptSeqWindowSize: The size of the sequence window used to detect duplicate or out-of-order packets.
        :param encryptSeqLimits: The maximum valid encryption sequence value.
        """
        self._amIFirstNodeToHello:bool = amIFirstNodeToHello
        self._encryptSeqWindowSize:int = encryptSeqWindowSize
        self._encryptSeqLimits:int = encryptSeqLimits

        self._salt:bytes = os.urandom(SecurePacketElementSize.ENCRYPTION_SALT)
        self._hybridKEM:HybridKEM = HybridKEM()

        self._sharedSecret:bytes | None = None
        self._chachaKey:ChaCha20Poly1305 | None = None
        self._seq:int = 0

        self._otherPartySeq:int = 0
        self._otherPartySeqBitmap:int = 0
        self._encryptSeqWindowMask:int = (1 << encryptSeqWindowSize) - 1
        self._encryptNoncePrefix:bytes = bytes(
            (0x01 if amIFirstNodeToHello else 0x00,)
        ) + b"\x00" * (_CHACHA20_POLY1305_NONCE_SIZE - PacketElementSize.SEQ - 1)
        self._decryptNoncePrefix:bytes = bytes(
            (0x00 if amIFirstNodeToHello else 0x01,)
        ) + b"\x00" * (_CHACHA20_POLY1305_NONCE_SIZE - PacketElementSize.SEQ - 1)

    @property
    def myHybridKEMPublicKeyBytes(self) -> bytes:
        """
        The raw hybrid KEM public key bytes (X25519 + ML-KEM-768) to send
        to the other party during the hello exchange.
        """
        return self._hybridKEM.publicKeyBytes

    def _deriveKey(self, sharedSecret:bytes) -> None:
        """
        Derive the session key from the KEM shared secret.

        :param sharedSecret: The shared secret from encapsulate/decapsulate.
        :raises Exception: If the key has already been derived.
        """
        if self._chachaKey is not None:
            raise Exception("Shared secret and ChaCha20-Poly1305 key are already derived.")
        self._sharedSecret = HKDF(
            algorithm=SHA256(),
            length=32,
            salt=self._salt,
            info=HYBRID_KEM_DERIVE_KEY_INFO
        ).derive(sharedSecret)
        self._chachaKey = ChaCha20Poly1305(
            HKDF(
                algorithm=SHA256(),
                length=32,
                salt=self._salt,
                info=CHACHA20_POLY1305_KEY_INFO
            ).derive(self._sharedSecret)
        )

    def encrypt(self, data:bytes) -> tuple[int, bytes]:
        """
        Encrypt data with the next sequence number.

        :param data: The plaintext bytes to encrypt.
        :return: A tuple of the sequence number used and the ciphertext bytes.
        :raises Exception: If the key has not been derived yet.
        :raises EncrypterOverflowException: If the next sequence number would
            exceed the configured limit. The sequence number is not consumed
            in that case.
        """
        if self._chachaKey is None:
            raise Exception("Shared secret and ChaCha20-Poly1305 key are not derived yet.")

        if self._seq + 1 > self._encryptSeqLimits:
            raise EncrypterOverflowException(self._seq + 1, data)
        self._seq += 1

        nonce = self._encryptNoncePrefix + self._seq.to_bytes(PacketElementSize.SEQ, "big")
        return self._seq, self._chachaKey.encrypt(nonce, data, None)

    def decrypt(self, encryptedData:bytes, seq:int) -> bytes | None:
        """
        Decrypt data and check its sequence number against the replay window.

        :param encryptedData: The ciphertext bytes to decrypt.
        :param seq: The sequence number the sender used for this packet.
        :return: The decrypted plaintext bytes, or None if the packet is
            invalid: authentication failed, the sequence number is a replay,
            or it fell behind the replay window.
        :raises Exception: If the key has not been derived yet.
        :raises EncrypterOverflowException: If an authentic packet arrives
            with a sequence number above the configured limit.
        """
        if self._chachaKey is None:
            raise Exception("Shared secret and ChaCha20-Poly1305 key are not derived yet.")
        if seq < 1:
            return None

        nonce = self._decryptNoncePrefix + seq.to_bytes(PacketElementSize.SEQ, "big")

        try:
            data = self._chachaKey.decrypt(nonce, encryptedData, None)
        except InvalidTag:
            return None

        if seq > self._encryptSeqLimits:
            raise EncrypterOverflowException(seq, data)

        if seq > self._otherPartySeq:
            diff = seq - self._otherPartySeq
            self._otherPartySeqBitmap = (self._otherPartySeqBitmap << diff) & self._encryptSeqWindowMask
            self._otherPartySeqBitmap |= 1
            self._otherPartySeq = seq
        else:
            diff = self._otherPartySeq - seq
            if diff < self._encryptSeqWindowSize:
                if (self._otherPartySeqBitmap >> diff) & 1:
                    return None
                self._otherPartySeqBitmap |= (1 << diff)
            else:
                return None

        return data

    @property
    def salt(self) -> bytes:
        """
        The salt bytes used in the HKDF derivation. The first node generates
        it and sends it to the second node during the hello exchange.
        """
        return self._salt
    @salt.setter
    def salt(self, salt:bytes) -> None:
        """
        Set the salt received from the other party. Must be set before derive.
        """
        self._salt = salt

class EncrypterOnFirstNode(Encrypter):
    """
    Encrypter for the node that initiates the hello exchange.

    It generates the salt, sends its hybrid KEM public key and the salt to
    the other party, and derives the session key from the ciphertext that
    comes back.
    """
    def __init__(self, encryptSeqWindowSize:int, encryptSeqLimits:int = MAX_SEQ_OF_SECURE_NET):
        """
        Initialize the encrypter for the initiating side.

        :param encryptSeqWindowSize: The size of the sequence window used to detect duplicate or out-of-order packets.
        :param encryptSeqLimits: The maximum valid encryption sequence value.
        """
        super().__init__(True, encryptSeqWindowSize, encryptSeqLimits)
    def derive(self, cipherText:bytes) -> None:
        """
        Derive the session key from the ciphertext sent back by the other party.

        :param cipherText: The KEM ciphertext received from the other party.
        :raises Exception: If the key has already been derived.
        """
        sharedSecret = self._hybridKEM.decapsulate(cipherText)
        self._deriveKey(sharedSecret)

class EncrypterOnSecondNode(Encrypter):
    """
    Encrypter for the node that responds to the hello exchange.

    It receives the other party's hybrid KEM public key and salt,
    encapsulates a shared secret against that public key, derives the
    session key, and sends the ciphertext back.
    """
    def __init__(self, salt:bytes, encryptSeqWindowSize:int, encryptSeqLimits:int = MAX_SEQ_OF_SECURE_NET):
        """
        Initialize the encrypter for the responding side.

        :param salt: The salt received from the other party.
        :param encryptSeqWindowSize: The size of the sequence window used to detect duplicate or out-of-order packets.
        :param encryptSeqLimits: The maximum valid encryption sequence value.
        """
        super().__init__(False, encryptSeqWindowSize, encryptSeqLimits)
        self._salt = salt
    def derive(self, otherPartyPublicKeyBytes:bytes) -> bytes:
        """
        Encapsulate a shared secret against the other party's public key
        and derive the session key from it.

        :param otherPartyPublicKeyBytes: The hybrid KEM public key bytes
            received from the other party.
        :return: The KEM ciphertext to send back to the other party.
        :raises Exception: If the key has already been derived.
        """
        cipherText, sharedSecret = self._hybridKEM.encapsulate(otherPartyPublicKeyBytes)
        self._deriveKey(sharedSecret)
        return cipherText
