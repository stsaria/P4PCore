
from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PrivateKey

from P4PCore.common.model.NodeIdentify import NodeIdentify
from P4PCore.common.model.HashableMLDSA65PublicKey import HashableMLDSA65PublicKey


class TestNodeIdentify:
    def testCreate(self):
        privateKey = MLDSA65PrivateKey.generate()
        pubKey = HashableMLDSA65PublicKey(privateKey.public_key().public_bytes_raw())
        node = NodeIdentify(ip="127.0.0.1", port=8080, publicKey=pubKey)
        assert node.ip == "127.0.0.1"
        assert node.port == 8080

    def testAddr(self):
        privateKey = MLDSA65PrivateKey.generate()
        pubKey = HashableMLDSA65PublicKey(privateKey.public_key().public_bytes_raw())
        node = NodeIdentify(ip="127.0.0.1", port=8080, publicKey=pubKey)
        assert node.addr == ("127.0.0.1", 8080)

    def testHash(self):
        privateKey = MLDSA65PrivateKey.generate()
        pubKey = HashableMLDSA65PublicKey(privateKey.public_key().public_bytes_raw())
        node1 = NodeIdentify(ip="127.0.0.1", port=8080, publicKey=pubKey)
        node2 = NodeIdentify(ip="127.0.0.1", port=8080, publicKey=pubKey)
        assert hash(node1) == hash(node2)

    def testEquality(self):
        privateKey = MLDSA65PrivateKey.generate()
        pubKey = HashableMLDSA65PublicKey(privateKey.public_key().public_bytes_raw())
        node1 = NodeIdentify(ip="127.0.0.1", port=8080, publicKey=pubKey)
        node2 = NodeIdentify(ip="127.0.0.1", port=8080, publicKey=pubKey)
        assert node1 == node2

    def testInequality(self):
        privateKey1 = MLDSA65PrivateKey.generate()
        privateKey2 = MLDSA65PrivateKey.generate()
        pubKey1 = HashableMLDSA65PublicKey(privateKey1.public_key().public_bytes_raw())
        pubKey2 = HashableMLDSA65PublicKey(privateKey2.public_key().public_bytes_raw())
        node1 = NodeIdentify(ip="127.0.0.1", port=8080, publicKey=pubKey1)
        node2 = NodeIdentify(ip="127.0.0.1", port=8080, publicKey=pubKey2)
        assert node1 != node2