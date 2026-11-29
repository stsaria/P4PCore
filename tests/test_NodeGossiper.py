import os
import asyncio
import pytest

from P4PCore.P4PRunner import P4PRunner
from P4PCore.common.model.NodeIdentify import NodeIdentify
from P4PCore.common.model.HashableEd25519PublicKey import HashableEd25519PublicKey

from P4PCore.plugin.append.nodeGossiper.NodeGossiper import *
from P4PCore.plugin.append.nodeGossiper.event.NodeGossipRecvedEvent import NodeGossipRecvedEvent
from P4PCore.plugin.append.nodeGossiper.event.NodeWillGossipEvent import NodeWillGossipEvent
from P4PCore.plugin.append.nodeGossiper.util.NodeIdentifyConverter import nodeIdentifyToBytes


def _makeNode(port: int = 12345, ip: str = "127.0.0.1") -> NodeIdentify:
    return NodeIdentify(
        ip=ip,
        port=port,
        hashableEd25519PublicKey=HashableEd25519PublicKey(os.urandom(32)),
    )

class TestNodeGossiper:
    @pytest.mark.asyncio
    async def testAddAndDeleteNodeUpdatesDHTRoutingTable(self):
        runner = P4PRunner()
        dht = DHT(runner)
        nodeGossiper = NodeGossiper(runner, dht=dht)
        node = _makeNode()

        assert nodeGossiper.addNode(node)
        assert any(node in bucket for bucket in dht.routingTable.values())

        nodeGossiper.deleteNode(node)
        assert all(node not in bucket for bucket in dht.routingTable.values())

    @pytest.mark.asyncio
    async def testCreateStartsEmptyWhenStorageIsEmpty(self):
        runner = P4PRunner()
        nodeGossiper = NodeGossiper(runner)

        assert nodeGossiper.nodeIdentifies == set()
        assert nodeGossiper._gossiper.gossips == []

    @pytest.mark.asyncio
    async def testGetAddrsIncludesBootstrapNodes(self):
        bootstrapNode = ("127.0.0.1", 12345)
        runner = P4PRunner()
        nodeGossiper = NodeGossiper(runner, bootstrapNodes={bootstrapNode})

        assert await nodeGossiper.getAddrs() == {bootstrapNode}

    @pytest.mark.asyncio
    async def testAddNode(self):
        runner = P4PRunner()
        nodeGossiper = NodeGossiper(runner)
        await runner.begin()

        node = _makeNode()
        assert nodeGossiper.addNode(node)
        assert node in nodeGossiper.nodeIdentifies
        assert nodeIdentifyToBytes(node) in nodeGossiper._gossiper.gossips

    @pytest.mark.asyncio
    async def testAddNodeDuplicateReturnsFalse(self):
        runner = P4PRunner()
        nodeGossiper = NodeGossiper(runner)
        await runner.begin()

        node = _makeNode()
        assert nodeGossiper.addNode(node)
        assert not nodeGossiper.addNode(node)
        assert len(nodeGossiper.nodeIdentifies) == 1

    @pytest.mark.asyncio
    async def testAddNodeRollsBackStorageWhenGossiperIsFull(self):
        runner = P4PRunner()
        nodeGossiper = NodeGossiper(runner, maximumNodesCount=1)
        await runner.begin()

        firstNode = _makeNode()
        secondNode = _makeNode(port=11235)

        assert nodeGossiper.addNode(firstNode)
        assert not nodeGossiper.addNode(secondNode)

        nodeIdentifies = nodeGossiper.nodeIdentifies
        assert firstNode in nodeIdentifies
        assert secondNode not in nodeIdentifies

    @pytest.mark.asyncio
    async def testDeleteNode(self):
        runner = P4PRunner()
        nodeGossiper = NodeGossiper(runner)
        await runner.begin()

        node = _makeNode()
        nodeGossiper.addNode(node)

        nodeGossiper.deleteNode(node)
        assert node not in nodeGossiper.nodeIdentifies
        assert nodeIdentifyToBytes(node) not in nodeGossiper._gossiper.gossips

    @pytest.mark.asyncio
    async def testOnNodeGossipRecvedAddsValidNodeToStorage(self):
        runner = P4PRunner()

        runner2 = P4PRunner()
        dht2 = DHT(runner2)
        nodeGossiper2 = NodeGossiper(runner2, dht=dht2)
        await runner.begin()
        await runner2.begin()
        await nodeGossiper2.begin()

        port = runner._net._protocolV4.transport.get_extra_info("sockname")[1]
        node = NodeIdentify(ip="127.0.0.1", port=port, hashableEd25519PublicKey=runner.ed25519Signer.publicKey)
        event = NodeGossipRecvedEvent(nodeIdentifyToBytes(node), node.addr)
        await nodeGossiper2.onNodeGossipRecved(event)

        await asyncio.sleep(0.1)

        assert node in nodeGossiper2.nodeIdentifies
        assert any(node in bucket for bucket in dht2.routingTable.values())

    @pytest.mark.asyncio
    async def testOnNodeGossipRecvedIgnoresInvalidData(self):
        runner = P4PRunner()
        nodeGossiper = NodeGossiper(runner)
        await runner.begin()

        garbage = os.urandom(GOSSIP_SIZE)
        event = NodeGossipRecvedEvent(garbage, ("127.0.0.1", 9999))
        await nodeGossiper.onNodeGossipRecved(event)

        assert nodeGossiper.nodeIdentifies == set()

        await runner.end()

    @pytest.mark.asyncio
    async def testOnNodeGossipRecvedDoesNotRequeueStoredNode(self):
        runner = P4PRunner()
        dht = DHT(runner)
        nodeGossiper = NodeGossiper(runner, dht=dht)
        node = _makeNode()

        assert nodeGossiper.addNode(node)
        event = NodeGossipRecvedEvent(nodeIdentifyToBytes(node), node.addr)
        await nodeGossiper.onNodeGossipRecved(event)
        assert nodeGossiper._addNodesQueue == set()
        assert any(node in bucket for bucket in dht.routingTable.values())

    @pytest.mark.asyncio
    async def testProbeNodesRunsCandidatesConcurrently(self, monkeypatch):
        runner = P4PRunner()
        dht = DHT(runner)
        nodeGossiper = NodeGossiper(runner, dht=dht, discoveryConcurrency=2)
        nodes = [_makeNode(port=10001), _makeNode(port=10002)]
        active = 0
        peak = 0

        async def ping(addr, timeoutSeconds=None):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.01)
            active -= 1
            return 0.01

        monkeypatch.setattr(runner.pingPongNet, "ping", ping)
        await nodeGossiper._probeNodes(nodes)

        assert peak == 2
        assert all(node in nodeGossiper.nodeIdentifies for node in nodes)
        assert all(
            any(node in bucket for bucket in dht.routingTable.values())
            for node in nodes
        )

    @pytest.mark.asyncio
    async def testProbeNodesRemovesNodeAfterFailureThreshold(self, monkeypatch):
        runner = P4PRunner()
        dht = DHT(runner)
        nodeGossiper = NodeGossiper(runner, dht=dht, nodeFailureThreshold=2)
        node = _makeNode()
        assert nodeGossiper.addNode(node)
        assert any(node in bucket for bucket in dht.routingTable.values())

        async def ping(addr, timeoutSeconds=None):
            return None

        monkeypatch.setattr(runner.pingPongNet, "ping", ping)
        await nodeGossiper._probeNodes([node])
        assert node in nodeGossiper.nodeIdentifies
        assert any(node in bucket for bucket in dht.routingTable.values())

        await nodeGossiper._probeNodes([node])
        assert node not in nodeGossiper.nodeIdentifies
        assert all(node not in bucket for bucket in dht.routingTable.values())

    @pytest.mark.asyncio
    async def testProbeDiscoveryAddrRemovesNodeAfterFailureThreshold(self, monkeypatch):
        runner = P4PRunner()
        dht = DHT(runner)
        nodeGossiper = NodeGossiper(
            runner,
            dht=dht,
            nodeFailureThreshold=2,
        )
        node = _makeNode()
        assert nodeGossiper.addNode(node)

        async def ping(addr, timeoutSeconds=None):
            return None

        monkeypatch.setattr(runner.pingPongNet, "ping", ping)
        await nodeGossiper._probeDiscoveryAddr(node.addr)
        assert any(node in bucket for bucket in dht.routingTable.values())

        await nodeGossiper._probeDiscoveryAddr(node.addr)
        assert node not in nodeGossiper.nodeIdentifies
        assert all(node not in bucket for bucket in dht.routingTable.values())

    def testOnWillGossipOnlySendsNodesMatchingRecipientAddressFamily(self):
        runner = P4PRunner()
        nodeGossiper = NodeGossiper(runner)

        sender = _makeNode(port=0, ip="")
        ipv4Node = _makeNode(ip="192.0.2.1")
        ipv6Node = _makeNode(ip="2001:db8::1")
        gossipContent = b"".join(
            nodeIdentifyToBytes(node)
            for node in (sender, ipv4Node, ipv6Node)
        )

        for recipientIp, expectedNode in (
            ("198.51.100.1", ipv4Node),
            ("2001:db8::2", ipv6Node),
        ):
            event = NodeWillGossipEvent(gossipContent, (recipientIp, 12345))
            runner.eventsManager.triggerEventSync(event)

            assert event.gossipContent == (
                nodeIdentifyToBytes(sender)
                + nodeIdentifyToBytes(expectedNode)
            )

    @pytest.mark.asyncio
    async def testEndToEndGossipPropagatesNodeBetweenPeers(self):
        runner = P4PRunner()
        nodeGossiper = NodeGossiper(runner)
        await runner.begin()
        await nodeGossiper.begin()
        
        runner2 = P4PRunner()
        nodeGossiper2 = NodeGossiper(runner2)
        await runner2.begin()

        await asyncio.sleep(0)

        port = runner2._net._protocolV4.transport.get_extra_info("sockname")[1]
        node = NodeIdentify(ip="127.0.0.1", port=port, hashableEd25519PublicKey=runner2.ed25519Signer.publicKey)
        nodeGossiper2.addNode(node)

        nodeGossiper2._gossiper._gossip(
            (
                "127.0.0.1",
                runner._net._protocolV4.transport.get_extra_info("sockname")[1],
            ),
            nodeIdentifyToBytes(node)
        )

        await asyncio.sleep(0.1)

        assert node in nodeGossiper.nodeIdentifies
    
    @pytest.mark.asyncio
    async def testAddNodeWithPingCallbackAddsNodeAfterSuccessfulPing(self):
        runner = P4PRunner()
        dht = DHT(runner)
        nodeGossiper = NodeGossiper(runner, dht=dht)

        runner2 = P4PRunner()
        
        await runner.begin()
        await runner2.begin()

        node = NodeIdentify(
            ip="127.0.0.1",
            port=runner2._net._protocolV4.transport.get_extra_info("sockname")[1],
            hashableEd25519PublicKey=runner2.ed25519Signer.publicKey
        )

        pingCallbackCalled = False

        def pingCallback():
            nonlocal pingCallbackCalled
            pingCallbackCalled = True

        assert nodeGossiper.addNode(node, pingAndAddCallback=pingCallback)
        await asyncio.sleep(0.1)

        assert node in nodeGossiper.nodeIdentifies
        assert any(node in bucket for bucket in dht.routingTable.values())
        assert pingCallbackCalled

    @pytest.mark.asyncio
    async def testAddNodeWithPingCallbackDoesNotAddNodeAfterFailedPing(self):
        runner = P4PRunner()
        dht = DHT(runner)
        nodeGossiper = NodeGossiper(runner, dht=dht)
        await runner.begin()

        node = _makeNode(ip="127.0.0.1", port=0)  # Assuming this port is not open
        pingCallbackCalled = False

        def pingCallback():
            nonlocal pingCallbackCalled
            pingCallbackCalled = True

        assert nodeGossiper.addNode(node, pingAndAddCallback=pingCallback)
        await asyncio.sleep(0.1)

        assert node not in nodeGossiper.nodeIdentifies
        assert all(node not in bucket for bucket in dht.routingTable.values())
        assert not pingCallbackCalled