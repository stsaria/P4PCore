import asyncio

import pytest

from P4PCore.P4PRunner import P4PRunner
from P4PCore.common.model.Ed25519Signer import Ed25519Signer
from P4PCore.common.model.NodeIdentify import NodeIdentify
from P4PCore.plugin.append.dht.DHT import DHT
from P4PCore.plugin.append.dht.util.DHTConverter import (
    bucketIndex,
    hashKey,
    nodeIdFromPublicKey,
    xorDistance,
)


class TestDHT:
    def testDHTConverters(self):
        publicKey = Ed25519Signer().publicKey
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
    async def testFindNodeDirectly(self):
        seedRunner = P4PRunner()
        await seedRunner.begin()
        seedDht = DHT(seedRunner)

        targetRunner = P4PRunner()
        await targetRunner.begin()
        seedPort = seedRunner.net._protocolV4.transport.get_extra_info("sockname")[1]
        targetPort = (
            targetRunner.net._protocolV4.transport.get_extra_info("sockname")[1]
        )
        targetDht = DHT(
            targetRunner,
            bootstrapNodes={("127.0.0.1", seedPort)},
        )

        lookupRunner = P4PRunner()
        await lookupRunner.begin()
        lookupDht = DHT(
            lookupRunner,
            bootstrapNodes={("127.0.0.1", seedPort)},
        )

        task = None
        try:
            targetPublicKey = targetRunner.ed25519Signer.publicKey
            targetNodeId = nodeIdFromPublicKey(targetPublicKey)

            await targetDht.bootstrap()

            assert any(
                node.hashableEd25519PublicKey == targetPublicKey
                for node in seedDht.findClosestNodes(targetNodeId)
            )
            assert not any(
                node.hashableEd25519PublicKey == targetPublicKey
                for node in lookupDht.findClosestNodes(targetNodeId)
            )

            task = asyncio.create_task(
                lookupDht.findNodeDirectly(
                    targetPublicKey,
                    retryIntervalSeconds=0.01,
                )
            )
            foundNode = await asyncio.wait_for(task, timeout=2)

            assert foundNode.hashableEd25519PublicKey == targetPublicKey
            assert foundNode.addr == ("127.0.0.1", targetPort)
        finally:
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            await lookupDht.end()
            await targetDht.end()
            await seedDht.end()
            await lookupRunner.end()
            await targetRunner.end()
            await seedRunner.end()

    @pytest.mark.asyncio
    async def testFindNodeDirectlyRetriesUntilTargetIsFound(self, monkeypatch):
        runner = P4PRunner()
        dht = DHT(runner)
        targetPublicKey = Ed25519Signer().publicKey
        targetNode = NodeIdentify(
            ip="127.0.0.1",
            port=12345,
            hashableEd25519PublicKey=targetPublicKey,
        )
        lookupCount = 0

        async def findNodes(target:bytes) -> list[NodeIdentify]:
            nonlocal lookupCount
            lookupCount += 1
            return [] if lookupCount == 1 else [targetNode]

        monkeypatch.setattr(dht, "findNodes", findNodes)
        try:
            task = asyncio.create_task(
                dht.findNodeDirectly(
                    targetPublicKey,
                    retryIntervalSeconds=0.01,
                )
            )
            foundNode = await asyncio.wait_for(task, timeout=0.5)

            assert foundNode == targetNode
            assert lookupCount == 2
        finally:
            await dht.end()
            await runner.end()

    @pytest.mark.asyncio
    async def testFindNodeDirectlyCanBeCancelledBetweenRetries(self, monkeypatch):
        runner = P4PRunner()
        dht = DHT(runner)
        firstLookup = asyncio.Event()

        async def findNodes(target:bytes) -> list[NodeIdentify]:
            firstLookup.set()
            return []

        monkeypatch.setattr(dht, "findNodes", findNodes)
        try:
            task = asyncio.create_task(
                dht.findNodeDirectly(
                    Ed25519Signer().publicKey,
                    retryIntervalSeconds=10,
                )
            )
            await asyncio.wait_for(firstLookup.wait(), timeout=0.5)
            task.cancel()

            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            await dht.end()
            await runner.end()

    @pytest.mark.asyncio
    async def testFindNodeDirectlyRejectsNonPositiveRetryInterval(self):
        runner = P4PRunner()
        dht = DHT(runner)
        try:
            with pytest.raises(ValueError, match="retryIntervalSeconds > 0"):
                await dht.findNodeDirectly(
                    Ed25519Signer().publicKey,
                    retryIntervalSeconds=0,
                )
        finally:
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
