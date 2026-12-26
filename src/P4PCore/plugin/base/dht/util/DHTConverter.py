import hashlib

from P4PCore.common.model.HashableEd25519PublicKey import HashableEd25519PublicKey
from P4PCore.plugin.base.dht.protocol.Protocol import DHTConstants


def idFromPublicKey(publicKey:HashableEd25519PublicKey) -> bytes:
    """
    Derive a 32-byte DHT ID from an encoded Ed25519 public key.

    :param publicKeyBytes: The Ed25519 public key bytes.
    :return: The 32-byte DHT ID.
    """
    return hashlib.sha256(publicKey.publicKeyBytes).digest()


def hashKey(key:bytes) -> bytes:
    """
    Hash an arbitrary key unless it is already a 32-byte ID.

    :param key: The arbitrary key or 32-byte ID.
    :return: The 32-byte DHT key.
    """
    return hashlib.sha256(key).digest() if len(key) != DHTConstants.ID_SIZE else key


def xorDistance(left:bytes, right:bytes) -> int:
    """
    Calculate the integer XOR distance between two 32-byte IDs.

    :param left: The first 32-byte ID.
    :param right: The second 32-byte ID.
    :return: The integer XOR distance.
    :raises ValueError: If either ID is not 32 bytes.
    """
    if len(left) != DHTConstants.ID_SIZE or len(right) != DHTConstants.ID_SIZE:
        raise ValueError("len(left) == DHTConstants.ID_SIZE && len(right) == DHTConstants.ID_SIZE")
    return int.from_bytes(bytes(a ^ b for a, b in zip(left, right)), "big")


def bucketIndex(targetId:bytes, localId:bytes) -> int:
    """
    Calculate the routing-table bucket index for an ID.

    :param targetId: The remote 32-byte ID.
    :param localId: The local 32-byte ID.
    :return: The bucket index from 0 through 255.
    :raises ValueError: If either ID is not 32 bytes.
    """
    distanceValue = xorDistance(targetId, localId)
    if distanceValue == 0:
        return 0
    return 255 - (distanceValue.bit_length() - 1)
