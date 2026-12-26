import asyncio

import pytest

from P4PCore.P4PRunner import P4PRunner
from P4PCore.common.model.Ed25519Signer import Ed25519Signer
from P4PCore.common.model.NodeIdentify import NodeIdentify
from P4PCore.plugin.append.nodeDht.NodeDHT import NodeDHT
from P4PCore.plugin.base.dht.util.DHTConverter import idFromPublicKey


class TestNodeDHT:
    @pytest.mark.asyncio
    async def testFindNodeDirectly(self):
        seedRunner = P4PRunner()
        await seedRunner.begin()
        seedDht = NodeDHT(seedRunner)

        targetRunner = P4PRunner()
        await targetRunner.begin()
        seedPort = seedRunner.net._protocolV4.transport.get_extra_info("sockname")[1]
        targetPort = (
            targetRunner.net._protocolV4.transport.get_extra_info("sockname")[1]
        )
        targetDht = NodeDHT(
            targetRunner,
            bootstrapNodes={("127.0.0.1", seedPort)},
        )

        lookupRunner = P4PRunner()
        await lookupRunner.begin()
        lookupDht = NodeDHT(
            lookupRunner,
            bootstrapNodes={("127.0.0.1", seedPort)},
        )

        task = None
        try:
            targetPublicKey = targetRunner.ed25519Signer.publicKey
            targetNodeId = idFromPublicKey(targetPublicKey)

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
        dht = NodeDHT(runner)
        targetPublicKey = Ed25519Signer().publicKey
        targetNode = NodeIdentify(
            ip="127.0.0.1",
            port=12345,
            hashableEd25519PublicKey=targetPublicKey,
        )
        lookupCount = 0

        async def findContacts(target:bytes) -> list[NodeIdentify]:
            nonlocal lookupCount
            lookupCount += 1
            return [] if lookupCount == 1 else [targetNode]

        monkeypatch.setattr(dht.dht, "findContacts", findContacts)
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
        dht = NodeDHT(runner)
        firstLookup = asyncio.Event()

        async def findContacts(target:bytes) -> list[NodeIdentify]:
            firstLookup.set()
            return []

        monkeypatch.setattr(dht.dht, "findContacts", findContacts)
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
        dht = NodeDHT(runner)
        try:
            with pytest.raises(ValueError, match="retryIntervalSeconds > 0"):
                await dht.findNodeDirectly(
                    Ed25519Signer().publicKey,
                    retryIntervalSeconds=0,
                )
        finally:
            await dht.end()
            await runner.end()

