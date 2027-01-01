import socket
from socket import AF_INET6, AF_INET

from P4PCore.common.util.BytesCoverter import *
from P4PCore.common.model.NodeIdentify import NodeIdentify
from P4PCore.common.model.HashableMLDSA65PublicKey import HashableMLDSA65PublicKey
from P4PCore.common.util import BytesSplitter
from P4PCore.plugin.append.nodeDht.protocol.Protocol import NodeDHTPacketElementSize

def nodeIdentifyToBytes(nodeIdentify:NodeIdentify) -> bytes:
    """
    Convert a NodeIdentify object to its bytes representation.

    If the NodeIdentify represents the sender's information, its IP address
    should be an empty string and its port should be 0.

    :param nodeIdentify: The NodeIdentify object to convert.
    :return: The bytes representation of the NodeIdentify.
    """

    if not (nodeIdentify.ip and nodeIdentify.port):
        # sender's info
        return (
            b"\x00" * (
                NodeDHTPacketElementSize.IP_ADDR_FAMILY
                + NodeDHTPacketElementSize.IP
                + NodeDHTPacketElementSize.PORT
            )
            + nodeIdentify.publicKey.publicKeyBytes
        )

    addrFamilyB = itob(
        addrFamily := (
            AF_INET6 if ":" in (ip := nodeIdentify.ip) else AF_INET
        ),
        NodeDHTPacketElementSize.IP_ADDR_FAMILY
    )

    ipB = socket.inet_pton(addrFamily, ip)

    return (
        addrFamilyB
        + ipB
        + b"\x00" * (NodeDHTPacketElementSize.IP - len(ipB))
        + itob(nodeIdentify.port, NodeDHTPacketElementSize.PORT)
        + nodeIdentify.publicKey.publicKeyBytes
    )


def bytesToNodeIdentify(nodeIdentifyB:bytes) -> NodeIdentify | None:
    """
    Convert a bytes representation to a NodeIdentify object.

    If the bytes represent the sender's information, the returned
    NodeIdentify will have an empty IP address and port 0.

    :param nodeIdentifyB: The bytes representation of the NodeIdentify.
    :return: A NodeIdentify object, or None if the address family is invalid.
    """

    addrFamilyB, ipB, portB, pubKeyB = BytesSplitter.split(
        nodeIdentifyB,
        NodeDHTPacketElementSize.IP_ADDR_FAMILY,
        NodeDHTPacketElementSize.IP,
        NodeDHTPacketElementSize.PORT,
        NodeDHTPacketElementSize.ML_DSA_65_PUBLIC_KEY
    )

    if not int.from_bytes(addrFamilyB) + int.from_bytes(ipB) + int.from_bytes(portB):
        # sender's info
        return NodeIdentify(
            ip="",
            port=0,
            publicKey=HashableMLDSA65PublicKey(pubKeyB)
        )

    addrFamilly = btoi(addrFamilyB)

    if addrFamilly == AF_INET:
        ipSize = NodeDHTPacketElementSize.IPV4
    elif addrFamilly == AF_INET6:
        ipSize = NodeDHTPacketElementSize.IPV6
    else:
        return

    ip = socket.inet_ntop(addrFamilly, ipB[:ipSize])
    port = btoi(portB)
    pubKey = HashableMLDSA65PublicKey(pubKeyB)

    return NodeIdentify(
        ip=ip,
        port=port,
        publicKey=pubKey
    )