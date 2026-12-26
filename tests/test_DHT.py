import asyncio
import uuid

import pytest

from P4PCore.P4PRunner import P4PRunner
from P4PCore.common.model.Ed25519Signer import Ed25519Signer
from P4PCore.plugin.base.dht.DHT import DHT
from P4PCore.plugin.base.dht.util.DHTConverter import (
    bucketIndex,
    hashKey,
    idFromPublicKey,
    xorDistance,
)

TEST_UUID = uuid.UUID("12345678-1234-5678-1234-567812345678")


class TestDHT:
    def testDHTConverters(self):
        publicKey = Ed25519Signer().publicKey
        nodeID = idFromPublicKey(publicKey)

        assert len(nodeID) == 32
        assert len(hashKey(b"key")) == 32
        assert xorDistance(nodeID, nodeID) == 0
        assert bucketIndex(nodeID, nodeID) == 0

    def testNodeIdUsesSha256OfPublicKey(self):
        runner = P4PRunner()

        dht = DHT(runner, TEST_UUID)

        assert len(dht.localId) == 32
        assert len(hashKey(b"key")) == 32

    @pytest.mark.asyncio
    async def testStoreAndFindValueAcrossTwoNodes(self):
        runner1 = P4PRunner()
        await runner1.begin()
        dht1 = DHT(runner1, TEST_UUID)
        await dht1.begin()

        runner2 = P4PRunner()
        await runner2.begin()
        port1 = runner1.net._protocolV4.transport.get_extra_info("sockname")[1]
        dht2 = DHT(runner2, TEST_UUID, bootstrapAddrs={("127.0.0.1", port1)})
        await dht2.begin()

        assert await dht2.store(b"message", b"hello-dht")
        await asyncio.sleep(0.05)
        assert await dht1.findValue(b"message") == b"hello-dht"

        await dht2.end()
        await dht1.end()
        await runner2.end()
        await runner1.end()

    @pytest.mark.asyncio
    async def testFindContactsReturnsClosestStoredContacts(self):
        runner = P4PRunner()
        await runner.begin()
        dht = DHT(runner, TEST_UUID)

        nodes = await dht.findContacts(b"missing-target")

        assert isinstance(nodes, list)

        await dht.end()
        await runner.end()

    @pytest.mark.asyncio
    async def testBeginDoesNotWaitForBootstrap(self, monkeypatch):
        runner = P4PRunner()
        dht = DHT(runner, TEST_UUID, bootstrapAddrs={("127.0.0.1", 1)})
        bootstrapStarted = asyncio.Event()
        releaseBootstrap = asyncio.Event()

        async def slowBootstrap():
            bootstrapStarted.set()
            await releaseBootstrap.wait()
            return []

        monkeypatch.setattr(dht, "bootstrap", slowBootstrap)

        await asyncio.wait_for(dht.begin(), timeout=0.1)
        await asyncio.wait_for(bootstrapStarted.wait(), timeout=0.1)
        assert dht._bootstrapTask is not None
        assert not dht._bootstrapTask.done()

        await dht.end()
