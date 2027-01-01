import pytest
from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PrivateKey

from P4PCore.plugin.append.nodeDht.util.NodeIdentifyConverter import nodeIdentifyToBytes, bytesToNodeIdentify
from P4PCore.common.model.NodeIdentify import NodeIdentify
from P4PCore.common.model.HashableMLDSA65PublicKey import HashableMLDSA65PublicKey
from P4PCore.plugin.append.nodeDht.protocol.Protocol import NodeDHTPacketElementSize


class TestNodeIdentifyCodec:
    @pytest.mark.asyncio
    async def testNodeIdentifyToBytesSenderInfo(self):
        pubKey = HashableMLDSA65PublicKey(MLDSA65PrivateKey.from_seed_bytes(b"\x01" * 32).public_key().public_bytes_raw())
        pubKeyBytes = pubKey.publicKeyBytes
        nodeIdentify = NodeIdentify(ip="", port=0, publicKey=pubKey)

        resultBytes = nodeIdentifyToBytes(nodeIdentify)

        expectedPrefixSize = (
            NodeDHTPacketElementSize.IP_ADDR_FAMILY
            + NodeDHTPacketElementSize.IP
            + NodeDHTPacketElementSize.PORT
        )
        assert resultBytes[:expectedPrefixSize] == b"\x00" * expectedPrefixSize
        assert resultBytes[expectedPrefixSize:] == pubKeyBytes

    @pytest.mark.asyncio
    async def testNodeIdentifyToBytesIPv4(self):
        pubKey = HashableMLDSA65PublicKey(MLDSA65PrivateKey.from_seed_bytes(b"\x02" * 32).public_key().public_bytes_raw())
        pubKeyBytes = pubKey.publicKeyBytes
        nodeIdentify = NodeIdentify(ip="192.168.1.10", port=8080, publicKey=pubKey)

        resultBytes = nodeIdentifyToBytes(nodeIdentify)
        
        recovered = bytesToNodeIdentify(resultBytes)
        assert recovered is not None
        assert recovered.ip == "192.168.1.10"
        assert recovered.port == 8080
        assert recovered.publicKey.publicKeyBytes == pubKeyBytes

    @pytest.mark.asyncio
    async def testNodeIdentifyToBytesIPv6(self):
        pubKey = HashableMLDSA65PublicKey(MLDSA65PrivateKey.from_seed_bytes(b"\x03" * 32).public_key().public_bytes_raw())
        pubKeyBytes = pubKey.publicKeyBytes
        nodeIdentify = NodeIdentify(ip="2001:db8::1", port=9090, publicKey=pubKey)

        resultBytes = nodeIdentifyToBytes(nodeIdentify)

        recovered = bytesToNodeIdentify(resultBytes)
        assert recovered is not None
        assert recovered.ip == "2001:db8::1"
        assert recovered.port == 9090
        assert recovered.publicKey.publicKeyBytes == pubKeyBytes

    @pytest.mark.asyncio
    async def testBytesToNodeIdentifySenderInfo(self):
        pubKeyBytes = MLDSA65PrivateKey.generate().public_key().public_bytes_raw()
        expectedPrefixSize = (
            NodeDHTPacketElementSize.IP_ADDR_FAMILY
            + NodeDHTPacketElementSize.IP
            + NodeDHTPacketElementSize.PORT
        )
        dummyBytes = b"\x00" * expectedPrefixSize + pubKeyBytes

        nodeIdentify = bytesToNodeIdentify(dummyBytes)
        assert nodeIdentify is not None
        assert nodeIdentify.ip == ""
        assert nodeIdentify.port == 0
        assert nodeIdentify.publicKey.publicKeyBytes == pubKeyBytes

    @pytest.mark.asyncio
    async def testBytesToNodeIdentifyInvalidFamily(self):
        invalidAddrFamilyB = (99).to_bytes(NodeDHTPacketElementSize.IP_ADDR_FAMILY, "big")
        ipB = b"\x00" * NodeDHTPacketElementSize.IP
        portB = (8080).to_bytes(NodeDHTPacketElementSize.PORT, "big")
        pubKeyBytes = MLDSA65PrivateKey.generate().public_key().public_bytes_raw()

        invalidBytes = invalidAddrFamilyB + ipB + portB + pubKeyBytes

        result = bytesToNodeIdentify(invalidBytes)
        assert result is None