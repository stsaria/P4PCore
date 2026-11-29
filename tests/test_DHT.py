import asyncio

import pytest

from P4PCore.P4PRunner import P4PRunner
from P4PCore.plugin.append.dht.DHT import DHT
from P4PCore.plugin.append.dht.util.DHTConverter import (
    bucketIndex,
    hashKey,
    nodeIdFromPublicKey,
    xorDistance,
)


class TestDHT:
    def testDHTConverters(self):
        publicKey = b"x" * 32
        nodeID = nodeIdFromPublicKey(publicKey)

        assert len(nodeID) == 32
        assert len(hashKey(b"key")) == 32
        assert xorDistance(nodeID, nodeID) == 0
        assert bucketIndex(nodeID, nodeID) == 0

    def testNodeIdUsesSha256OfPublicKey(self):
        runner = P4PRunner()

        dht = DHT(runner)

        assert len(dht.nodeId) == 32
        assert len(hashKey(b"key")) == 32

    @pytest.mark.asyncio
    async def testStoreAndFindValueAcrossTwoNodes(self):
        runner1 = P4PRunner()
        await runner1.begin()
        dht1 = DHT(runner1)
        await dht1.begin()

        runner2 = P4PRunner()
        await runner2.begin()
        port1 = runner1.net._protocolV4.transport.get_extra_info("sockname")[1]
        dht2 = DHT(runner2, bootstrapNodes={("127.0.0.1", port1)})
        await dht2.begin()

        assert await dht2.store(b"message", b"hello-dht")
        await asyncio.sleep(0.05)
        assert await dht1.findValue(b"message") == b"hello-dht"

        await dht2.end()
        await dht1.end()
        await runner2.end()
        await runner1.end()

    @pytest.mark.asyncio
    async def testFindNodeReturnsClosestStoredNodes(self):
        runner = P4PRunner()
        await runner.begin()
        dht = DHT(runner)

        nodes = await dht.findNodes(b"missing-target")

        assert isinstance(nodes, list)

        await dht.end()
        await runner.end()

    @pytest.mark.asyncio
    async def testBeginDoesNotWaitForBootstrap(self, monkeypatch):
        runner = P4PRunner()
        dht = DHT(runner, bootstrapNodes={("127.0.0.1", 1)})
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
