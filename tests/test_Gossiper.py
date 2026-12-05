from uuid import uuid4
import pytest
import asyncio
import os

from P4PCore.P4PRunner import P4PRunner
from P4PCore.plugin.base.gossiper.Gossiper import Gossiper
from P4PCore.plugin.base.gossiper.event.GossipRecvedEvent import GossipRecvedEvent
from P4PCore.plugin.base.gossiper.event.WillGossipEvent import WillGossipEvent
from P4PCore.common.manager.Events import EventListener
from P4PCore.common.util.BytesCoverter import itob
from P4PCore.core.protocol.Protocol import PacketElementSize, PacketFlag

PLUGIN_UUID = uuid4()
GOSSIP_LENGTH = 10
MAX_GOSSIP_COUNT_PER_MESSAGE = 10

class TestGossiper:
    @pytest.mark.asyncio
    async def testSyncHandlesGossipWithUnknownOrigin(self, monkeypatch):
        runner = P4PRunner()
        recipient = ("127.0.0.1", 12345)
        sentPackets = []
        gossipContent = os.urandom(GOSSIP_LENGTH)

        async def getAddrs():
            return {recipient}

        gossiper = Gossiper(
            runner,
            PLUGIN_UUID,
            GOSSIP_LENGTH,
            MAX_GOSSIP_COUNT_PER_MESSAGE,
            getAddrs,
            GossipRecvedEvent,
        )
        assert gossiper.addGossip(gossipContent)
        monkeypatch.setattr(
            runner.net,
            "sendTo",
            lambda packet, addr: sentPackets.append((packet, addr)),
        )

        await gossiper.sync()

        assert sentPackets

    def testGossipDispatchesWillGossipEventAndSendsUpdatedContent(self, monkeypatch):
        runner = P4PRunner()
        gossiper = Gossiper(
            runner,
            PLUGIN_UUID,
            GOSSIP_LENGTH,
            MAX_GOSSIP_COUNT_PER_MESSAGE,
            lambda: None,
            GossipRecvedEvent,
            willGossipEventClass=WillGossipEvent,
        )
        recipient = ("127.0.0.1", 12345)
        receivedEvents = []
        sentPackets = []
        updatedContent = b"updated gossip"

        class WillGossipListener:
            @EventListener
            def onWillGossip(self, event:WillGossipEvent):
                receivedEvents.append(event)
                event.gossipContent = updatedContent

        runner.eventsManager.registerListener(WillGossipListener())
        monkeypatch.setattr(
            runner.net,
            "sendTo",
            lambda packet, addr: sentPackets.append((packet, addr)),
        )

        gossiper._gossip(recipient, b"original gossip")

        expectedPacket = (
            itob(PacketFlag.USER, PacketElementSize.PACKET_FLAG)
            + PLUGIN_UUID.bytes
            + updatedContent
        )
        assert len(receivedEvents) == 1
        assert receivedEvents[0].to == recipient
        assert sentPackets == [(expectedPacket, recipient)]

    def testGossipIsNotSentWhenWillGossipEventIsCanceled(self, monkeypatch):
        runner = P4PRunner()
        gossiper = Gossiper(
            runner,
            PLUGIN_UUID,
            GOSSIP_LENGTH,
            MAX_GOSSIP_COUNT_PER_MESSAGE,
            lambda: None,
            GossipRecvedEvent,
            willGossipEventClass=WillGossipEvent,
        )
        sentPackets = []

        class WillGossipListener:
            @EventListener
            def onWillGossip(self, event:WillGossipEvent):
                event.cancel()

        runner.eventsManager.registerListener(WillGossipListener())
        monkeypatch.setattr(
            runner.net,
            "sendTo",
            lambda packet, addr: sentPackets.append((packet, addr)),
        )

        gossiper._gossip(("127.0.0.1", 12345), b"gossip")

        assert sentPackets == []

    @pytest.mark.asyncio
    async def testEndStopsSyncTask(self):
        runner = P4PRunner()
        gossiper = Gossiper(
            runner,
            PLUGIN_UUID,
            GOSSIP_LENGTH,
            MAX_GOSSIP_COUNT_PER_MESSAGE,
            lambda: None,
            GossipRecvedEvent,
        )
        await runner.begin()
        await gossiper.begin()

        syncerTask = gossiper._syncerTask
        assert syncerTask is not None
        await gossiper.end()

        assert syncerTask.done()
        await runner.end()

    @pytest.mark.asyncio
    async def testGossip(self):
        runner = P4PRunner()
        gossiper = Gossiper(runner, PLUGIN_UUID, GOSSIP_LENGTH, MAX_GOSSIP_COUNT_PER_MESSAGE, lambda:None, GossipRecvedEvent)

        l = []
        gossipContent = os.urandom(GOSSIP_LENGTH)
        class GossipRecvedHandler:
            @EventListener
            async def onGossipRecved(self, e:GossipRecvedEvent):
                if e.gossipContent != gossipContent:
                    return
                l.append(1)
        runner.eventsManager.registerListener(GossipRecvedHandler())

        await runner.begin()
        await gossiper.begin()

        runner2 = P4PRunner()
        gossiper2 = Gossiper(runner2, PLUGIN_UUID, GOSSIP_LENGTH, MAX_GOSSIP_COUNT_PER_MESSAGE, lambda:None, GossipRecvedEvent)
        await runner2.begin()
        await gossiper2.begin()

        gossipContent = os.urandom(GOSSIP_LENGTH)
        
        gossiper2._gossip(
            ("127.0.0.1", runner.net._protocolV4.transport.get_extra_info("sockname")[1]),
            gossipContent
        )

        await asyncio.sleep(0.1)

        assert len(l)

        await gossiper.end()
        await runner.end()
        await gossiper2.end()
        await runner2.end()

    @pytest.mark.asyncio
    async def testGossipTTL(self):
        runner = P4PRunner()

        async def getAddrs():
            return []
        gossiper = Gossiper(
            runner, PLUGIN_UUID, GOSSIP_LENGTH, MAX_GOSSIP_COUNT_PER_MESSAGE, getAddrs,
            GossipRecvedEvent,
            gossipTTLSeconds=0.2,
            minimumSavedDataCount=0
        )
        await runner.begin()
        await gossiper.begin()

        gossipContent = os.urandom(GOSSIP_LENGTH)
        gossiper.addGossip(gossipContent)
        assert len(gossiper._gossipBytesToFoundTimesAndAddrs) == 1

        await asyncio.sleep(0.1)
        assert len(gossiper._gossipBytesToFoundTimesAndAddrs) == 1

        await asyncio.sleep(0.2)
        assert len(gossiper._gossipBytesToFoundTimesAndAddrs) == 0

        await gossiper.end()
        await runner.end()

    @pytest.mark.asyncio
    async def testGossipTTLWithMinimumSavedDataCount(self):
        runner = P4PRunner()

        async def getAddrs():
            return []
        gossiper = Gossiper(
            runner, PLUGIN_UUID, GOSSIP_LENGTH, MAX_GOSSIP_COUNT_PER_MESSAGE, getAddrs,
            GossipRecvedEvent, 
            gossipTTLSeconds=0.2,
            minimumSavedDataCount=1
        )
        await runner.begin()
        await gossiper.begin()

        gossipContent = os.urandom(GOSSIP_LENGTH)
        gossiper.addGossip(gossipContent)
        assert len(gossiper._gossipBytesToFoundTimesAndAddrs) == 1

        await asyncio.sleep(0.3)
        assert len(gossiper._gossipBytesToFoundTimesAndAddrs) == 1

        await gossiper.end()
        await runner.end()

    @pytest.mark.asyncio
    async def testSync(self):
        runner = P4PRunner()
        l = []
        gossipContent = os.urandom(GOSSIP_LENGTH)
        class GossipRecvedHandler:
            @EventListener
            async def onGossipRecved(self, e:GossipRecvedEvent):
                if e.gossipContent != gossipContent:
                    return
                l.append(1)
        runner.eventsManager.registerListener(GossipRecvedHandler())
        runner2 = P4PRunner()

        await runner.begin()

        async def getAddrs():
            return [("127.0.0.1", runner._net._protocolV4.transport.get_extra_info("sockname")[1])]

        gossiper = Gossiper(
            runner, PLUGIN_UUID, GOSSIP_LENGTH, MAX_GOSSIP_COUNT_PER_MESSAGE, getAddrs,
            GossipRecvedEvent, 
            syncIntervalSeconds=0.1, gossipTTLSeconds=10
        )
        gossiper2 = Gossiper(
            runner2, PLUGIN_UUID, GOSSIP_LENGTH, MAX_GOSSIP_COUNT_PER_MESSAGE, getAddrs,
            GossipRecvedEvent, 
            syncIntervalSeconds=1, gossipTTLSeconds=10
        )
        
        await runner2.begin()
        await gossiper2.begin()
        
        gossiper2.addGossip(gossipContent)

        assert len(gossiper._gossipBytesToFoundTimesAndAddrs) == 0
        assert not len(l)

        await asyncio.sleep(0.3)

        assert len(l) == 1

        await runner.end()
        await gossiper2.end()
        await runner2.end()

    @pytest.mark.asyncio
    async def testSyncSendsRequiredGossipWithoutStoredGossips(self):
        runner = P4PRunner()
        runner2 = P4PRunner()
        gossipContent = os.urandom(GOSSIP_LENGTH)
        recvedGossips = []

        class GossipRecvedHandler:
            @EventListener
            async def onGossipRecved(self, event:GossipRecvedEvent):
                recvedGossips.append(event.gossipContent)

        runner2.eventsManager.registerListener(GossipRecvedHandler())
        Gossiper(
            runner2,
            PLUGIN_UUID,
            GOSSIP_LENGTH,
            MAX_GOSSIP_COUNT_PER_MESSAGE,
            lambda: asyncio.sleep(0, result=set()),
            GossipRecvedEvent,
        )

        await runner.begin()
        await runner2.begin()
        addr = ("127.0.0.1", runner2.net._protocolV4.transport.get_extra_info("sockname")[1])
        gossiper = Gossiper(
            runner,
            PLUGIN_UUID,
            GOSSIP_LENGTH,
            MAX_GOSSIP_COUNT_PER_MESSAGE,
            lambda: asyncio.sleep(0, result={addr}),
            GossipRecvedEvent,
            requiredGossip=gossipContent,
        )
        await gossiper.sync()
        await asyncio.sleep(0.1)

        assert recvedGossips == [gossipContent]
        await runner.end()
        await runner2.end()

    @pytest.mark.asyncio
    async def testDontSyncByGricesMaximOfQuantityRule(self):
        runner = P4PRunner()
        l = []
        gossipContent = os.urandom(GOSSIP_LENGTH)
        class GossipRecvedHandler:
            @EventListener
            async def onGossipRecved(self, e:GossipRecvedEvent):
                if e.gossipContent != gossipContent:
                    return
                l.append(1)
        runner.eventsManager.registerListener(GossipRecvedHandler())
        runner2 = P4PRunner()

        await runner.begin()

        async def getAddrs():
            return [("127.0.0.1", runner._net._protocolV4.transport.get_extra_info("sockname")[1])]

        gossiper = Gossiper(
            runner, PLUGIN_UUID, GOSSIP_LENGTH, MAX_GOSSIP_COUNT_PER_MESSAGE, getAddrs,
            GossipRecvedEvent, 
            syncIntervalSeconds=0.1, gossipTTLSeconds=10
        )
        gossiper2 = Gossiper(
            runner2, PLUGIN_UUID, GOSSIP_LENGTH, MAX_GOSSIP_COUNT_PER_MESSAGE, getAddrs,
            GossipRecvedEvent, 
            syncIntervalSeconds=1, gossipTTLSeconds=10
        )
        
        await runner2.begin()
        await gossiper2.begin()
        
        gossiper2.addGossip(gossipContent, (await getAddrs())[0])

        assert len(gossiper._gossipBytesToFoundTimesAndAddrs) == 0
        assert not len(l)

        await asyncio.sleep(0.3)

        assert len(l) == 0

        await runner.end()
        await gossiper2.end()
        await runner2.end()