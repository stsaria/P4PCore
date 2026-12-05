from __future__ import annotations

import asyncio
from asyncio import Event, Future, Task, TimeoutError
import os
import time
import uuid
from uuid import UUID

from P4PCore.P4PRunner import P4PRunner
from P4PCore.common.abstract.HasLoop import HasLoop
from P4PCore.common.model.HashableEd25519PublicKey import HashableEd25519PublicKey
from P4PCore.common.model.NodeIdentify import NodeIdentify
from P4PCore.core.abstract.NetHandler import NetHandler
from P4PCore.core.protocol.Protocol import PacketElementSize, PacketFlag
from P4PCore.common.util.BytesCoverter import itob
from P4PCore.plugin.append.dht.protocol.Protocol import DHTConstants, DHTPacketType
from P4PCore.plugin.append.dht.util.DHTConverter import (
    bucketIndex,
    hashKey,
    nodeIdFromPublicKey,
    xorDistance,
)
from P4PCore.plugin.append.nodeGossiper.util.NodeIdentifyConverter import (
    bytesToNodeIdentify,
    nodeIdentifyToBytes,
)

_PLUGIN_UUID_HEX = "8b5f91b70b2145cb8cfdb85df6ec3bd2"
_PROTOCOL_VERSION = "1"
_PLUGIN_UUID = uuid.uuid5(UUID(hex=_PLUGIN_UUID_HEX), _PROTOCOL_VERSION)
_DEFAULT_RPC_TIMEOUT_SECONDS = 2.0
_DEFAULT_VALUE_TTL_SECONDS = 3600.0
_DEFAULT_MAX_VALUE_BYTES = 4096
_DEFAULT_NODE_LOOKUP_RETRY_INTERVAL_SECONDS = 1.0
_MAX_LOOKUPS_WITHOUT_PROGRESS = 2
_DISTANCE_SENTINEL = 1 << DHTConstants.NODE_ID_BITS
_UNASSIGNED_LOCAL_PORT = 0


class DHT(NetHandler, HasLoop):
    """
    Provide a Kademlia-style distributed hash table.

    Node IDs are SHA-256 hashes of Ed25519 public keys, and node distance
    is calculated from the XOR of two 32-byte node IDs.
    """

    def __init__(
        self,
        runner:P4PRunner,
        bootstrapNodes:set[tuple[str, int]] | None = None,
        bucketSize:int = DHTConstants.BUCKET_SIZE,
        alpha:int = DHTConstants.ALPHA,
        rpcTimeoutSeconds:float = _DEFAULT_RPC_TIMEOUT_SECONDS,
        valueTTLSeconds:float = _DEFAULT_VALUE_TTL_SECONDS,
        maxValueBytes:int = _DEFAULT_MAX_VALUE_BYTES,
    ) -> None:
        """
        Create a DHT instance.

        :param runner: The P4PRunner instance used for networking and cryptographic identity.
        :param bootstrapNodes: Initial peer addresses used to join the DHT.
        :param bucketSize: Maximum number of nodes retained in a routing-table bucket (> 0).
        :param alpha: Maximum number of parallel RPC lookups (> 0).
        :param rpcTimeoutSeconds: Maximum time to wait for an RPC response (> 0).
        :param valueTTLSeconds: Maximum lifetime of a locally stored value (> 0).
        :param maxValueBytes: Maximum size of a stored value in bytes (> 0).
        :raises ValueError: If one of the numeric parameters is invalid.
        """
        if bucketSize <= 0:
            raise ValueError("bucketSize > 0")
        if alpha <= 0:
            raise ValueError("alpha > 0")
        if rpcTimeoutSeconds <= 0:
            raise ValueError("rpcTimeoutSeconds > 0")
        if valueTTLSeconds <= 0:
            raise ValueError("valueTTLSeconds > 0")
        if maxValueBytes <= 0:
            raise ValueError("maxValueBytes > 0")

        self._runner = runner
        self._bucketSize = bucketSize
        self._alpha = alpha
        self._rpcTimeoutSeconds = rpcTimeoutSeconds
        self._valueTTLSeconds = valueTTLSeconds
        self._maxValueBytes = maxValueBytes
        self._bootstrapNodes = set(bootstrapNodes or ())

        self._nodeID = nodeIdFromPublicKey(runner.ed25519Signer.publicKey)
        self._routingTable: dict[int, list[NodeIdentify]] = {}
        self._storage: dict[bytes, tuple[bytes, float]] = {}
        self._pending: dict[bytes, Future] = {}
        self._bootstrapTask: Task | None = None
        self._endEvent = Event()
        self._logger = runner.getLogger(__name__)

        if not runner.userNet.registerHandler(_PLUGIN_UUID.bytes, self):
            raise Exception("Failed to register the DHT handler")

    @property
    def nodeId(self) -> bytes:
        """Return this node's 32-byte DHT ID."""
        return self._nodeID

    @property
    def routingTable(self) -> dict[int, list[NodeIdentify]]:
        """Return a copy of the routing table grouped by Kademlia bucket index."""
        return {
            bucket: list(nodes)
            for bucket, nodes in self._routingTable.items()
        }

    def addNode(self, node:NodeIdentify) -> bool:
        """
        Add a verified node to the routing table.

        :param node: The verified node identity to add.
        :return: True if the node was added or moved to the tail of its bucket.
        """
        if not (node.ip and node.port):
            return False
        if node.hashableEd25519PublicKey.publicKeyBytes == self._runner.ed25519Signer.publicKey.publicKeyBytes:
            return False

        previous = {
            storedNode.addr: storedNode
            for bucket in self._routingTable.values()
            for storedNode in bucket
        }
        self._touchNode(node)
        bucket = self._routingTable.get(self._bucketIndex(node), [])
        return node in bucket or node.addr in previous

    def removeNode(self, node:NodeIdentify) -> bool:
        """
        Remove a node from the routing table.

        :param node: The node identity to remove.
        :return: True if the node was removed.
        """
        removed = False
        for bucketIndex, bucket in list(self._routingTable.items()):
            if node in bucket:
                bucket.remove(node)
                removed = True
            if not bucket:
                self._routingTable.pop(bucketIndex, None)
        return removed

    def _bucketIndex(self, node:NodeIdentify) -> int:
        """
        Return the routing-table bucket index for a node.
        
        :param node: A identification of the node to find the bucket for.
        :return: The bucket index (0-255) or 0 if the node is the same as this node.
        """
        nodeID = nodeIdFromPublicKey(node.hashableEd25519PublicKey)
        return bucketIndex(nodeID, self._nodeID)

    def _touchNode(self, node:NodeIdentify) -> None:
        if not (node.ip and node.port):
            return
        if node.hashableEd25519PublicKey.publicKeyBytes == self._runner.ed25519Signer.publicKey.publicKeyBytes:
            return

        bucketIndex = self._bucketIndex(node)
        bucket = self._routingTable.setdefault(bucketIndex, [])
        if node in bucket:
            bucket.remove(node)
            bucket.append(node)
        elif len(bucket) < self._bucketSize:
            bucket.append(node)
        else:
            oldest = bucket[0]
            self._routingTable[bucketIndex].insert(0, oldest)
            self._routingTable[bucketIndex].pop()

    def _localNode(self) -> NodeIdentify:
        localPort = _UNASSIGNED_LOCAL_PORT
        if transport := self._runner.net._protocolV4.transport:
            localPort = transport.get_extra_info("sockname")[1]
        return NodeIdentify(
            ip="",
            port=localPort,
            hashableEd25519PublicKey=self._runner.ed25519Signer.publicKey,
        )

    def _send(self, payload:bytes, addr:tuple[str, int]) -> bool:
        return self._runner.net.sendTo(
            itob(PacketFlag.USER, PacketElementSize.PACKET_FLAG)
            +_PLUGIN_UUID.bytes
            +payload,
            addr,
        )

    def _makeRPC(self, packetType:DHTPacketType, rpcID:bytes, target:bytes = b"", extra:bytes = b"") -> bytes:
        sender = nodeIdentifyToBytes(self._localNode())
        return (
            itob(packetType, DHTConstants.PACKET_TYPE_SIZE)
            +rpcID
            +sender
            +target
            +extra
        )

    def _senderNode(self, nodeBytes:bytes, addr:tuple[str, int]) -> NodeIdentify | None:
        node = bytesToNodeIdentify(nodeBytes)
        if node is None:
            return None
        if not (node.ip and node.port):
            node = NodeIdentify(
                ip=addr[0],
                port=addr[1],
                hashableEd25519PublicKey=node.hashableEd25519PublicKey,
            )
        return node

    async def handle(self, data:bytes, addr:tuple[str, int]) -> None:
        rpcHeaderSize = DHTConstants.PACKET_TYPE_SIZE+DHTConstants.RPC_ID_SIZE
        if len(data) < rpcHeaderSize:
            return

        packetType = DHTPacketType(int.from_bytes(
            data[:DHTConstants.PACKET_TYPE_SIZE],
            "big",
        ))
        rpcID = data[DHTConstants.PACKET_TYPE_SIZE:rpcHeaderSize]
        offset = rpcHeaderSize
        nodeSize = len(nodeIdentifyToBytes(
            NodeIdentify(
                ip="",
                port=_UNASSIGNED_LOCAL_PORT,
                hashableEd25519PublicKey=self._runner.ed25519Signer.publicKey,
            )
        ))

        if len(data) < offset+nodeSize:
            return
        sender = self._senderNode(data[offset:offset+nodeSize], addr)
        if sender is None:
            return
        offset += nodeSize
        self._touchNode(sender)

        if packetType == DHTPacketType.PING:
            self._send(self._makeRPC(DHTPacketType.PONG, rpcID), addr)
        elif packetType == DHTPacketType.PONG:
            if future := self._pending.pop(rpcID, None):
                if not future.done():
                    future.set_result((sender, None, []))
        elif packetType == DHTPacketType.FIND_NODE:
            if len(data) != offset+DHTConstants.NODE_ID_SIZE:
                return
            target = data[offset:offset+DHTConstants.NODE_ID_SIZE]
            nodes = self.findClosestNodes(target)
            nodesData = b"".join(nodeIdentifyToBytes(node) for node in nodes)
            extra = itob(len(nodes), DHTConstants.NODE_COUNT_SIZE)+nodesData
            self._send(
                self._makeRPC(DHTPacketType.FIND_NODE_RESPONSE, rpcID, extra=extra),
                addr,
            )
        elif packetType == DHTPacketType.FIND_NODE_RESPONSE:
            await self._resolveLookupResponse(rpcID, sender, data[offset:], returnValue=False)
        elif packetType == DHTPacketType.FIND_VALUE:
            if len(data) != offset+DHTConstants.NODE_ID_SIZE:
                return
            key = data[offset:offset+DHTConstants.NODE_ID_SIZE]
            valueRecord = self._storage.get(key)
            if valueRecord is not None:
                value, expiresAt = valueRecord
                if expiresAt > time.monotonic():
                    extra = (
                        itob(DHTConstants.VALUE_FOUND, DHTConstants.VALUE_FLAG_SIZE)
                        +itob(len(value), DHTConstants.VALUE_LENGTH_SIZE)
                        +value
                    )
                else:
                    self._storage.pop(key, None)
                    extra = (
                        itob(DHTConstants.VALUE_NOT_FOUND, DHTConstants.VALUE_FLAG_SIZE)
                        +itob(
                            DHTConstants.EMPTY_VALUE_LENGTH,
                            DHTConstants.VALUE_LENGTH_SIZE,
                        )
                    )
            else:
                extra = (
                    itob(DHTConstants.VALUE_NOT_FOUND, DHTConstants.VALUE_FLAG_SIZE)
                    +itob(
                        DHTConstants.EMPTY_VALUE_LENGTH,
                        DHTConstants.VALUE_LENGTH_SIZE,
                    )
                )
            nodes = self.findClosestNodes(key)
            extra += (
                itob(len(nodes), DHTConstants.NODE_COUNT_SIZE)
                +b"".join(nodeIdentifyToBytes(node) for node in nodes)
            )
            self._send(
                self._makeRPC(DHTPacketType.FIND_VALUE_RESPONSE, rpcID, extra=extra),
                addr,
            )
        elif packetType == DHTPacketType.FIND_VALUE_RESPONSE:
            await self._resolveLookupResponse(rpcID, sender, data[offset:], returnValue=True)
        elif packetType == DHTPacketType.STORE:
            if len(data) < (
                offset
                +DHTConstants.NODE_ID_SIZE
                +DHTConstants.STORE_METADATA_SIZE
            ):
                return
            keyEnd = offset+DHTConstants.NODE_ID_SIZE
            ttlEnd = keyEnd+DHTConstants.TTL_SIZE
            valueLengthEnd = ttlEnd+DHTConstants.VALUE_LENGTH_SIZE
            key = data[offset:keyEnd]
            ttl = int.from_bytes(data[keyEnd:ttlEnd], "big")
            valueLength = int.from_bytes(data[ttlEnd:valueLengthEnd], "big")
            value = data[valueLengthEnd:]
            if ttl <= 0 or valueLength != len(value) or len(value) > self._maxValueBytes:
                return
            self._storage[key] = (
                value,
                time.monotonic()+min(ttl, self._valueTTLSeconds),
            )
            self._send(self._makeRPC(DHTPacketType.STORE_RESPONSE, rpcID), addr)
        elif packetType == DHTPacketType.STORE_RESPONSE:
            if future := self._pending.pop(rpcID, None):
                if not future.done():
                    future.set_result((sender, None, []))

    async def _resolveLookupResponse(
        self,
        rpcID:bytes,
        sender:NodeIdentify,
        payload:bytes,
        returnValue:bool,
    ) -> None:
        future = self._pending.pop(rpcID, None)
        if future is None or future.done():
            return

        if returnValue:
            valueHeaderSize = DHTConstants.VALUE_RESPONSE_HEADER_SIZE
            if len(payload) < valueHeaderSize:
                future.set_result((sender, None, []))
                return
            found = int.from_bytes(
                payload[:DHTConstants.VALUE_FLAG_SIZE],
                "big",
            ) == DHTConstants.VALUE_FOUND
            valueLength = int.from_bytes(
                payload[
                    DHTConstants.VALUE_FLAG_SIZE:valueHeaderSize
                ],
                "big",
            )
            if len(payload) < (
                valueHeaderSize+valueLength+DHTConstants.NODE_COUNT_SIZE
            ):
                future.set_result((sender, None, []))
                return
            valueEnd = valueHeaderSize+valueLength
            value = payload[valueHeaderSize:valueEnd]
            nodeCountEnd = valueEnd+DHTConstants.NODE_COUNT_SIZE
            nodeCount = int.from_bytes(payload[valueEnd:nodeCountEnd], "big")
            nodesData = payload[nodeCountEnd:]
        else:
            if len(payload) < DHTConstants.NODE_COUNT_SIZE:
                future.set_result((sender, None, []))
                return
            found = False
            value = None
            nodeCountEnd = DHTConstants.NODE_COUNT_SIZE
            nodeCount = int.from_bytes(payload[:nodeCountEnd], "big")
            nodesData = payload[nodeCountEnd:]

        nodes = self._decodeNodes(nodesData, nodeCount)
        for node in nodes:
            self._touchNode(node)
        future.set_result((sender, value if found else None, nodes))

    def _decodeNodes(self, data:bytes,count: int) -> list[NodeIdentify]:
        nodeSize = len(nodeIdentifyToBytes(
            NodeIdentify(
                ip="",
                port=_UNASSIGNED_LOCAL_PORT,
                hashableEd25519PublicKey=self._runner.ed25519Signer.publicKey,
            )
        ))
        nodes: list[NodeIdentify] = []
        for index in range(count):
            start = index * nodeSize
            if start+nodeSize > len(data):
                break
            node = bytesToNodeIdentify(data[start:start+nodeSize])
            if node is not None and node.ip and node.port:
                nodes.append(node)
        return nodes

    def findClosestNodes(self, target: bytes) -> list[NodeIdentify]:
        """
        Return the locally known nodes closest to a target node ID.

        :param target: 32-byte target node ID.
        :return: At most bucketSize node identities ordered by XOR distance.
        """
        allNodes: dict[tuple[str, int], NodeIdentify] = {}
        for bucket in self._routingTable.values():
            for node in bucket:
                allNodes[node.addr] = node
        return sorted(
            allNodes.values(),
            key=lambda node: xorDistance(
                target,
                nodeIdFromPublicKey(node.hashableEd25519PublicKey),
            ),
        )[:self._bucketSize]

    async def _rpcLookup(
        self,
        packetType:DHTPacketType,
        addr:tuple[str, int],
        rpcTarget:bytes,
        extra:bytes = b"",
    ) -> tuple[NodeIdentify | None, bytes | None, list[NodeIdentify]]:
        rpcID = os.urandom(DHTConstants.RPC_ID_SIZE)
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[rpcID] = future
        payload = self._makeRPC(packetType, rpcID, rpcTarget, extra)
        if not self._send(payload, addr):
            self._pending.pop(rpcID, None)
            return None, None, []
        try:
            sender, value, nodes = await asyncio.wait_for(
                future,
                timeout=self._rpcTimeoutSeconds,
            )
            return sender, value, nodes
        except TimeoutError:
            return None, None, []
        finally:
            self._pending.pop(rpcID, None)

    async def pingNode(self, addr:tuple[str, int]) -> bool:
        """
        Check whether a peer responds to a DHT PING RPC.

        :param addr: Peer network address.
        :return: True if a PONG response was received; otherwise False.
        """
        sender, _, _ = await self._rpcLookup(DHTPacketType.PING, addr, b"")
        return sender is not None

    async def bootstrap(self) -> list[NodeIdentify]:
        """
        Ping bootstrap peers and perform an initial lookup for this node ID.

        :return: The closest nodes discovered during bootstrap.
        """
        seeds = [
            NodeIdentify(
                ip=ip,
                port=port,
                hashableEd25519PublicKey=self._runner.ed25519Signer.publicKey,
            )
            for ip, port in self._bootstrapNodes
        ]
        seedNodes = await asyncio.gather(
            *(self.pingNode(seed.addr) for seed in seeds)
        )
        _ = seedNodes
        return await self.findNodes(self._nodeID)

    async def findNodes(self, target:bytes) -> list[NodeIdentify]:
        """
        Iteratively find nodes closest to a target through parallel DHT RPCs.

        :param target: The ed25519 public key bytes for finding nearby nodes.
        :return: Closest known nodes ordered by XOR distance.
        """
        target = hashKey(target)
        candidates = {
            node.addr: node
            for node in (
                list(self.findClosestNodes(target))
                +[
                    NodeIdentify(
                        ip=ip,
                        port=port,
                        hashableEd25519PublicKey=self._runner.ed25519Signer.publicKey,
                    )
                    for ip, port in self._bootstrapNodes
                ]
            )
        }
        contacted: set[tuple[str, int]] = set()
        queriedWithoutProgress = 0

        while True:
            available = [
                node
                for node in candidates.values()
                if node.addr not in contacted
            ]
            available.sort(
                key=lambda node: xorDistance(
                    target,
                    nodeIdFromPublicKey(node.hashableEd25519PublicKey),
                )
            )
            batch = available[:self._alpha]
            if not batch:
                break

            before = min(
                (
                    xorDistance(
                        target,
                        nodeIdFromPublicKey(node.hashableEd25519PublicKey),
                    )
                    for node in candidates.values()
                ),
                default=_DISTANCE_SENTINEL,
            )
            results = await asyncio.gather(*(
                self._rpcLookup(DHTPacketType.FIND_NODE, node.addr, target)
                for node in batch
            ))
            for node in batch:
                contacted.add(node.addr)

            for sender, _, nodes in results:
                if sender is not None:
                    candidates[sender.addr] = sender
                    self._touchNode(sender)
                for foundNode in nodes:
                    candidates[foundNode.addr] = foundNode
                    self._touchNode(foundNode)

            after = min(
                (
                    xorDistance(
                        target,
                        nodeIdFromPublicKey(node.hashableEd25519PublicKey),
                    )
                    for node in candidates.values()
                ),
                default=_DISTANCE_SENTINEL,
            )
            if after >= before:
                queriedWithoutProgress += 1
            else:
                queriedWithoutProgress = 0
            if queriedWithoutProgress >= _MAX_LOOKUPS_WITHOUT_PROGRESS:
                break
            if len(contacted) >= self._bucketSize:
                break

        result = sorted(
            candidates.values(),
            key=lambda node: xorDistance(
                target,
                nodeIdFromPublicKey(node.hashableEd25519PublicKey),
            ),
        )
        return result[:self._bucketSize]

    async def findNodeDirectly(
        self,
        targetPublicKey:HashableEd25519PublicKey,
        retryIntervalSeconds:float = _DEFAULT_NODE_LOOKUP_RETRY_INTERVAL_SECONDS,
    ) -> NodeIdentify:
        """
        Find a node by its public key, retrying until it is discovered.

        :param targetPublicKey: The ed25519 public key for finding nearby nodes.
        :param retryIntervalSeconds: Delay between unsuccessful lookups (> 0).
        :return: The discovered node.
        :raises ValueError: If retryIntervalSeconds is not positive.

        This coroutine can be run as a background task and stopped by cancelling
        that task. It continues retrying indefinitely until the target is found.
        """
        if retryIntervalSeconds <= 0:
            raise ValueError("retryIntervalSeconds > 0")

        targetId = nodeIdFromPublicKey(targetPublicKey)
        while True:
            candidates = await self.findNodes(targetId)
            foundTarget = next(
                (
                    node for node in candidates
                    if nodeIdFromPublicKey(
                        node.hashableEd25519PublicKey
                    ) == targetId
                ),
                None,
            )
            if foundTarget is not None:
                return foundTarget
            await asyncio.sleep(retryIntervalSeconds)

    async def findValue(self, key:bytes) -> bytes | None:
        """
        Search the DHT for a value associated with a key.

        :param key: Arbitrary key or 32-byte DHT key.
        :return: The stored value if found; otherwise None.
        """
        key = hashKey(key)
        candidates = {
            node.addr: node
            for node in self.findClosestNodes(key)
        }
        candidates.update({
            (ip, port): NodeIdentify(
                ip=ip,
                port=port,
                hashableEd25519PublicKey=self._runner.ed25519Signer.publicKey,
            )
            for ip, port in self._bootstrapNodes
        })
        contacted: set[tuple[str, int]] = set()

        while True:
            batch = sorted(
                (
                    node for node in candidates.values()
                    if node.addr not in contacted
                ),
                key=lambda node: xorDistance(
                    key,
                    nodeIdFromPublicKey(node.hashableEd25519PublicKey),
                ),
            )[:self._alpha]
            if not batch:
                break

            results = await asyncio.gather(*(
                self._rpcLookup(DHTPacketType.FIND_VALUE, node.addr, key)
                for node in batch
            ))
            for node in batch:
                contacted.add(node.addr)
            for sender, value, nodes in results:
                if value is not None:
                    return value
                if sender is not None:
                    candidates[sender.addr] = sender
                    self._touchNode(sender)
                for foundNode in nodes:
                    candidates[foundNode.addr] = foundNode
                    self._touchNode(foundNode)
            if len(contacted) >= self._bucketSize:
                break

        return None

    async def store(self, key:bytes, value:bytes, ttlSeconds:float | None = None) -> bool:
        """
        Store a value locally and replicate it to the closest known nodes.

        :param key: Arbitrary key or 32-byte DHT key.
        :param value: Value to store.
        :param ttlSeconds: Optional requested lifetime, capped by valueTTLSeconds.
        :return: True if at least one peer accepts the STORE RPC.
        :raises ValueError: If the value is too large or TTL is non-positive.
        """
        if len(value) > self._maxValueBytes:
            raise ValueError("value <= maxValueBytes")
        key = hashKey(key)
        ttl = min(ttlSeconds or self._valueTTLSeconds, self._valueTTLSeconds)
        if ttl <= 0:
            raise ValueError("ttlSeconds > 0")

        self._storage[key] = (value, time.monotonic()+ttl)
        closest = await self.findNodes(key)
        if not closest:
            closest = [
                NodeIdentify(
                    ip=ip,
                    port=port,
                    hashableEd25519PublicKey=self._runner.ed25519Signer.publicKey,
                )
                for ip, port in self._bootstrapNodes
            ]

        extra = (
            itob(int(ttl), DHTConstants.TTL_SIZE)
            +itob(len(value), DHTConstants.VALUE_LENGTH_SIZE)
            +value
        )
        results = await asyncio.gather(*(
            self._rpcLookup(DHTPacketType.STORE, node.addr, key, extra)
            for node in closest[:self._bucketSize]
        ))
        return any(sender is not None for sender, _, _ in results)

    async def begin(self) -> None:
        """
        Start the DHT instance and bootstrap in the background.
        """
        self._endEvent.clear()
        if (
            self._bootstrapNodes
            and (self._bootstrapTask is None or self._bootstrapTask.done())
        ):
            self._bootstrapTask = asyncio.create_task(self.bootstrap())
            self._bootstrapTask.add_done_callback(self._onBootstrapDone)

    def _onBootstrapDone(self, task: Task) -> None:
        """
        Log bootstrap errors that occur in the background task.

        :param task: The completed bootstrap task.
        """
        if task.cancelled():
            return
        if error := task.exception():
            self._logger.warning(
                "DHT bootstrap failed",
                exc_info=(type(error), error, error.__traceback__),
            )

    async def end(self) -> None:
        """
        Stop the DHT instance and cancel pending RPC futures.
        """
        self._endEvent.set()
        if self._bootstrapTask and not self._bootstrapTask.done():
            self._bootstrapTask.cancel()
            await asyncio.gather(self._bootstrapTask, return_exceptions=True)
        for future in self._pending.values():
            if not future.done():
                future.cancel()
        self._pending.clear()
