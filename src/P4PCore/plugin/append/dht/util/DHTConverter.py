import hashlib

from P4PCore.common.model.HashableEd25519PublicKey import HashableEd25519PublicKey
from P4PCore.plugin.append.dht.protocol.Protocol import DHTConstants


def nodeIdFromPublicKey(publicKey:HashableEd25519PublicKey) -> bytes:
    """
    Derive a 32-byte DHT node ID from an encoded Ed25519 public key.

    :param publicKeyBytes: The Ed25519 public key bytes.
    :return: The 32-byte DHT node ID.
    """
    return hashlib.sha256(publicKey.publicKeyBytes).digest()


def hashKey(key:bytes) -> bytes:
    """
    Hash an arbitrary key unless it is already a 32-byte node ID.

    :param key: The arbitrary key or 32-byte node ID.
    :return: The 32-byte DHT key.
    """
    return hashlib.sha256(key).digest() if len(key) != DHTConstants.NODE_ID_SIZE else key


def xorDistance(left:bytes, right:bytes) -> int:
    """
    Calculate the integer XOR distance between two 32-byte node IDs.

    :param left: The first 32-byte node ID.
    :param right: The second 32-byte node ID.
    :return: The integer XOR distance.
    :raises ValueError: If either node ID is not 32 bytes.
    """
    if len(left) != DHTConstants.NODE_ID_SIZE or len(right) != DHTConstants.NODE_ID_SIZE:
        raise ValueError("len(left) == DHTConstants.NODE_ID_SIZE && len(right) == DHTConstants.NODE_ID_SIZE")
    return int.from_bytes(bytes(a ^ b for a, b in zip(left, right)), "big")


def bucketIndex(nodeID:bytes, localNodeID:bytes) -> int:
    """
    Calculate the routing-table bucket index for a node ID.

    :param nodeID: The remote 32-byte node ID.
    :param localNodeID: The local 32-byte node ID.
    :return: The bucket index from 0 through 255.
    :raises ValueError: If either node ID is not 32 bytes.
    """
    distanceValue = xorDistance(nodeID, localNodeID)
    if distanceValue == 0:
        return 0
    return 255 - (distanceValue.bit_length() - 1)
