from asyncio import Event, Task
import asyncio
from collections.abc import Callable
from socket import AF_INET, AF_INET6
from typing import Any
import uuid
import random
from uuid import UUID

from P4PCore.P4PRunner import P4PRunner
from P4PCore.plugin.append.nodeGossiper.event.NodeWillGossipEvent import NodeWillGossipEvent
from P4PCore.plugin.base.gossiper.Gossiper import Gossiper
from P4PCore.common.manager.Events import EventListener
from P4PCore.common.model.NodeIdentify import NodeIdentify
from P4PCore.common.util.BytesCoverter import *
from P4PCore.plugin.append.nodeGossiper.event.NodeGossipRecvedEvent import NodeGossipRecvedEvent
from P4PCore.plugin.append.nodeGossiper.protocol.Protocol import *
from P4PCore.plugin.append.nodeGossiper.util.NodeIdentifyConverter import *
from P4PCore.plugin.append.nodeGossiper.event.NodeAddedToGossiperEvent import NodeAddedToGossiperEvent
from P4PCore.plugin.append.dht.DHT import DHT

BASE_PLUGIN_UUID_HEX = "27416bf84dbd4a448cc12adf238aa5f6"
PROTOCOL_VERSION = "1"
PLUGIN_UUID = uuid.uuid5(UUID(hex=BASE_PLUGIN_UUID_HEX), PROTOCOL_VERSION)

class NodeGossiper:
    """
    A gossiper plugin that manages the gossiping of node information
    in a P2P network.
    """
    def __init__(
        self,
        runner:P4PRunner,
        dht:DHT | None=None,
        gossipTTLSeconds:int=5,
        syncNodeCountPerOneTime:int=5,
        syncIntervalSeconds:float=5,
        maximumNodesCount:int=100,
        minimumNodesCount:int=20,
        aliveTimeSeconds:float=30.0,
        aliveStorageNodesCount:int=1000,
        pingReusePreviousResult:bool=True,
        bootstrapNodes:set[tuple[str, int]] | None=None,
        discoveryIntervalSeconds:float=5.0,
        discoveryConcurrency:int=10,
        discoveryPingTimeoutSeconds:float | None=None,
        nodeFailureThreshold:int=3
    ) -> "NodeGossiper":
        """
        Create a new NodeGossiper instance.

        :param runner: The P4PRunner instance to use for networking and
            event management.
        :param dht: An optional DHT instance to use for node discovery and
            storage. If is None, you can only use classical node gossiping without DHT features.
        :param gossipTTLSeconds: The time-to-live for each node gossip
            message in seconds (> 0).
        :param syncNodeCountPerOneTime: The maximum number of nodes to
            synchronize with in one synchronization (> 0).
        :param syncIntervalSeconds: The interval between synchronization
            attempts in seconds (>= 0).
        :param maximumNodesCount: The maximum number of nodes to store (> 0).
        :param minimumNodesCount: The minimum number of nodes to store (>= 0).
        :param aliveTimeSeconds: The time a node is considered alive in seconds (> 0).
        :param aliveStorageNodesCount: The maximum number of alive nodes to store (> 0).
        :param pingReusePreviousResult: Whether to reuse previous alive result if available.
        :param bootstrapNodes: Initial peer addresses to contact for node discovery.
        :param discoveryIntervalSeconds: Interval between active health-discovery passes (>= 0).
        :param discoveryConcurrency: Maximum number of discovery probes to run concurrently (> 0).
        :param discoveryPingTimeoutSeconds: Optional per-probe timeout (<= the runner's ping timeout).
        :param nodeFailureThreshold: Consecutive probe failures before a stored node is removed (> 0).
        :return: An initialized NodeGossiper instance.
        """
        if aliveTimeSeconds <= 0:
            raise ValueError("aliveTimeSeconds > 0")
        elif aliveStorageNodesCount <= 0:
            raise ValueError("aliveStorageNodesCount > 0")
        elif discoveryIntervalSeconds < 0:
            raise ValueError("discoveryIntervalSeconds >= 0")
        elif discoveryConcurrency <= 0:
            raise ValueError("discoveryConcurrency > 0")
        elif discoveryPingTimeoutSeconds is not None and discoveryPingTimeoutSeconds <= 0:
            raise ValueError("discoveryPingTimeoutSeconds > 0")
        elif nodeFailureThreshold <= 0:
            raise ValueError("nodeFailureThreshold > 0")

        self._runner:P4PRunner = runner
        self._bootstrapNodes:set[tuple[str, int]] = set(bootstrapNodes or ())

        self._gossiper:Gossiper = Gossiper(
            runner,
            PLUGIN_UUID,
            GOSSIP_SIZE,
            MAXIMUM_GOSSIP_COUNT_PER_MESSAGE,
            self.getAddrs,
            NodeGossipRecvedEvent,
            gossipTTLSeconds=gossipTTLSeconds,
            syncNodeCountPerOneTime=syncNodeCountPerOneTime,
            syncIntervalSeconds=syncIntervalSeconds,
            maximumSavedDataCount=maximumNodesCount,
            minimumSavedDataCount=minimumNodesCount,
            requiredGossip=nodeIdentifyToBytes(
                NodeIdentify(
                    ip="",
                    port=0,
                    hashableEd25519PublicKey=runner.ed25519Signer.publicKey
                )
            ),
            willGossipEventClass=NodeWillGossipEvent
        )

        self._logger = self._runner.getLogger("NodeGossiper")
        self._addNodesQueue:set[NodeIdentify] = set()

        self._endEvent:Event = Event()
        self._dataReadyEvent:Event = Event()

        self._checkAndAddNodeLoopTask:Task | None = None
        self._discoveryLoopTask:Task | None = None
        self._discoveryIntervalSeconds = discoveryIntervalSeconds
        self._discoveryConcurrency = discoveryConcurrency
        self._discoveryPingTimeoutSeconds = discoveryPingTimeoutSeconds
        self._nodeFailureThreshold = nodeFailureThreshold
        self._nodeFailures:dict[tuple[str, int], int] = {}

        self._pingReusePreviousResult:bool = pingReusePreviousResult
        self._dht:DHT | None = dht

        self._runner.eventsManager.registerListener(self)
    
    def addNode(self, nodeIdentify:NodeIdentify, pingAndAddCallback:Callable[[], Any] | None = None) -> bool:
        """
        Add a node to the gossiper and node storage.

        If adding the gossip fails after the node has been added to storage,
        the storage operation is rolled back.

        :param nodeIdentify: The NodeIdentify object of the node to add.
        :param pingAndAddCallback A callback function to be executed after the node is successfully added and pinged. If None, no callback is executed.
        :return: Details on whether the node was successfully added.
        """
        def f():
            if not self._gossiper.addGossip(nodeIdentifyToBytes(nodeIdentify), nodeIdentify.addr):
                return False
            if self._dht is not None:
                if not self._dht.addNode(nodeIdentify):
                    self._gossiper.deleteGossip(nodeIdentifyToBytes(nodeIdentify))
                    return False
            return True
            
        if pingAndAddCallback:
            self._runner.pingPongNet.pingWithCallback(
                nodeIdentify.addr,
                self._pingReusePreviousResult,
                lambda _: f() and pingAndAddCallback(),
                None
            )
            return True
        else:
            return f()
    
    def deleteNode(self, nodeIdentify:NodeIdentify) -> None:
        """
        Remove a node from the gossiper and node storage.

        :param nodeIdentify: The NodeIdentify object of the node to remove.
        """
        self._gossiper.deleteGossip(
            nodeIdentifyToBytes(nodeIdentify)
        )
        if self._dht is not None:
            self._dht.removeNode(nodeIdentify)

    @property
    def nodeIdentifies(self) -> set[NodeIdentify]:
        """
        All NodeIdentify objects currently stored by the gossiper.
        """
        return {bytesToNodeIdentify(n) for n in self._gossiper.gossips}

    async def getAddrs(self) -> set[tuple[str, int]]:
        """
        Return the addresses of all nodes currently stored by the gossiper.

        :return: A collection of node addresses.
        """
        return {n.addr for n in self.nodeIdentifies} | self._bootstrapNodes

    @EventListener
    async def onNodeGossipRecved(
        self,
        event:NodeGossipRecvedEvent
    ) -> None:
        recvedNode = event.recvedNode

        if recvedNode is None:
            self._logger.warning(
                "Recved invalid node gossip. gossipContent:%s",
                str(event._gossipContent)
            )
            return
        elif not (recvedNode.ip and recvedNode.port):
            # sender's info
            recvedNode = NodeIdentify(
                ip=event.addr[0],
                port=event.addr[1],
                hashableEd25519PublicKey=recvedNode.hashableEd25519PublicKey
            )

        recvedNodeB = nodeIdentifyToBytes(recvedNode)
        if recvedNodeB in self._gossiper.gossips and self._dht is not None:
            self._dht.addNode(recvedNode)
            return
        self._addNodesQueue.add(recvedNode)
        self._dataReadyEvent.set()
        self._logger.debug(
            "Node was added to checking queue. nodeId:%s",
            nodeIdentifyToBytes(recvedNode).hex()
        )

    @EventListener
    def onWillGossip(
        self,
        event: NodeWillGossipEvent
    ) -> None:
        familySize = NodeGossiperPacketElementSize.IP_ADDR_FAMILY
        willRecvNodeAddrFamilyB = itob(
            AF_INET6 if ":" in event.to[0] else AF_INET,
            familySize
        )
        payload = event.gossipContent
        payloadSize = len(payload)
        mv = memoryview(payload)
        fixedPayload = bytearray(mv[:GOSSIP_SIZE])
        for start in range(GOSSIP_SIZE, payloadSize-GOSSIP_SIZE+1, GOSSIP_SIZE):
            if mv[start : start + familySize] == willRecvNodeAddrFamilyB:
                fixedPayload.extend(mv[start : start + GOSSIP_SIZE])
        event.gossipContent = bytes(fixedPayload)

    def _pingCallbackForAddNode(self, nodeIdentify:NodeIdentify) -> None:
        if self.addNode(nodeIdentify):
            if self._dht is not None:
                self._dht.addNode(nodeIdentify)
            self._runner.eventsManager.triggerEventSync(
                NodeAddedToGossiperEvent(nodeIdentify)
            )
    async def _checkAndAddNodeLoop(self) -> None:
        while not self._endEvent.is_set():
            if not self._addNodesQueue:
                await self._dataReadyEvent.wait()
                self._dataReadyEvent.clear()
                if self._endEvent.is_set():
                    break
                continue

            batch = [
                self._addNodesQueue.pop()
                for _ in range(min(self._discoveryConcurrency, len(self._addNodesQueue)))
            ]
            await self._probeNodes(batch)

    async def _probeNodes(self, nodes:list[NodeIdentify]) -> None:
        if not nodes:
            return

        async def probe(node:NodeIdentify) -> tuple[NodeIdentify, bool]:
            elapsed = await self._runner.pingPongNet.ping(
                node.addr,
                timeoutSeconds=self._discoveryPingTimeoutSeconds,
            )
            return node, elapsed is not None

        results = await asyncio.gather(
            *(probe(node) for node in nodes),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, BaseException):
                continue
            node, reachable = result
            if reachable:
                self._nodeFailures.pop(node.addr, None)
                self._pingCallbackForAddNode(node)
            else:
                failures = self._nodeFailures.get(node.addr, 0) + 1
                self._nodeFailures[node.addr] = failures
                if failures >= self._nodeFailureThreshold:
                    self.deleteNode(node)
                    self._nodeFailures.pop(node.addr, None)

    async def _discoveryLoop(self) -> None:
        while not self._endEvent.is_set():
            await asyncio.sleep(self._discoveryIntervalSeconds)
            if self._endEvent.is_set():
                break

            storedNodes = list(self.nodeIdentifies)
            candidates = storedNodes + [
                NodeIdentify(
                    ip=ip,
                    port=port,
                    hashableEd25519PublicKey=self._runner.ed25519Signer.publicKey,
                )
                for ip, port in self._bootstrapNodes
            ]
            uniqueCandidates = {
                (node.ip, node.port): node
                for node in candidates
            }
            sample = random.sample(
                list(uniqueCandidates.values()),
                min(self._discoveryConcurrency, len(uniqueCandidates)),
            )
            storedAddrs = {node.addr for node in storedNodes}
            await asyncio.gather(*(
                self._probeDiscoveryAddr(node.addr)
                for node in sample
                if node.addr in storedAddrs
                or node.addr in self._bootstrapNodes
            ))

    async def _probeDiscoveryAddr(self, addr:tuple[str, int]) -> None:
        elapsed = await self._runner.pingPongNet.ping(
            addr,
            timeoutSeconds=self._discoveryPingTimeoutSeconds,
        )
        if elapsed is not None:
            self._nodeFailures.pop(addr, None)
            return
        if addr not in self._bootstrapNodes:
            failures = self._nodeFailures.get(addr, 0) + 1
            self._nodeFailures[addr] = failures
            if failures >= self._nodeFailureThreshold:
                for node in list(self.nodeIdentifies):
                    if node.addr == addr:
                        self.deleteNode(node)
                self._nodeFailures.pop(addr, None)
    async def begin(self) -> None:
        """
        Start the gossiper sync task and background node checking loop.
        """
        self._logger.info("NodeGossiper sync task starting.")
        self._endEvent.clear()
        self._dataReadyEvent.clear()
        self._checkAndAddNodeLoopTask = asyncio.create_task(self._checkAndAddNodeLoop())
        self._discoveryLoopTask = asyncio.create_task(self._discoveryLoop())
        await self._gossiper.begin()
    
    async def end(self) -> None:
        """
        Stop the gossiper sync task, signal events to unblock background loops, and wait for task completion.
        """
        self._logger.info("NodeGossiper sync task stopping.")
        await self._gossiper.end()
        if not self._checkAndAddNodeLoopTask:
            return
        self._endEvent.set()
        self._dataReadyEvent.set()
        tasks = [self._checkAndAddNodeLoopTask]
        if self._discoveryLoopTask:
            tasks.append(self._discoveryLoopTask)
        await asyncio.gather(*tasks)