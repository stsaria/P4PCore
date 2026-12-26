from __future__ import annotations

import asyncio
import uuid
from uuid import UUID

from P4PCore.P4PRunner import P4PRunner
from P4PCore.common.model.HashableEd25519PublicKey import HashableEd25519PublicKey
from P4PCore.common.model.NodeIdentify import NodeIdentify
from P4PCore.plugin.base.dht.DHT import DHT
from P4PCore.plugin.base.dht.protocol.Protocol import DHTConstants
from P4PCore.plugin.base.dht.util.DHTConverter import idFromPublicKey

BASE_PLUGIN_UUID_HEX = "8b5f91b70b2145cb8cfdb85df6ec3bd2"
PROTOCOL_VERSION = "1"
PLUGIN_UUID = uuid.uuid5(UUID(hex=BASE_PLUGIN_UUID_HEX), PROTOCOL_VERSION)

_DEFAULT_NODE_LOOKUP_RETRY_INTERVAL_SECONDS = 1.0
_DEFAULT_RPC_TIMEOUT_SECONDS = 2.0
_DEFAULT_VALUE_TTL_SECONDS = 3600.0
_DEFAULT_MAX_VALUE_BYTES = 4096


class NodeDHT:
    """
    A DHT plugin that discovers nodes in a P2P network.

    Node discovery is built on the generic DHT for arbitrary data,
    in the same way NodeGossiper is built on Gossiper.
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
        Create a NodeDHT instance.

        :param runner: The P4PRunner instance used for networking and cryptographic identity.
        :param bootstrapNodes: Initial peer addresses used to join the DHT.
        :param bucketSize: Maximum number of nodes retained in a routing-table bucket (> 0).
        :param alpha: Maximum number of parallel RPC lookups (> 0).
        :param rpcTimeoutSeconds: Maximum time to wait for an RPC response (> 0).
        :param valueTTLSeconds: Maximum lifetime of a locally stored value (> 0).
        :param maxValueBytes: Maximum size of a stored value in bytes (> 0).
        :raises ValueError: If one of the numeric parameters is invalid.
        """
        self._runner = runner
        self._dht = DHT(
            runner,
            PLUGIN_UUID,
            bootstrapAddrs=bootstrapNodes,
            bucketSize=bucketSize,
            alpha=alpha,
            rpcTimeoutSeconds=rpcTimeoutSeconds,
            valueTTLSeconds=valueTTLSeconds,
            maxValueBytes=maxValueBytes,
        )

    @property
    def dht(self) -> DHT:
        """Return the underlying generic DHT for arbitrary data."""
        return self._dht

    @property
    def nodeId(self) -> bytes:
        """Return this node's 32-byte DHT ID."""
        return self._dht.localId

    @property
    def routingTable(self) -> dict[int, list[NodeIdentify]]:
        """Return a copy of the routing table grouped by Kademlia bucket index."""
        return self._dht.routingTable

    def addNode(self, node:NodeIdentify) -> bool:
        """
        Add a verified node to the routing table.

        :param node: The verified node identity to add.
        :return: True if the node was added or moved to the tail of its bucket.
        """
        return self._dht.addContact(node)

    def removeNode(self, node:NodeIdentify) -> bool:
        """
        Remove a node from the routing table.

        :param node: The node identity to remove.
        :return: True if the node was removed.
        """
        return self._dht.removeContact(node)

    def findClosestNodes(self, target:bytes) -> list[NodeIdentify]:
        """
        Return the locally known nodes closest to a target node ID.

        :param target: 32-byte target node ID.
        :return: At most bucketSize node identities ordered by XOR distance.
        """
        return self._dht.findClosestContacts(target)

    async def bootstrap(self) -> list[NodeIdentify]:
        """
        Ping bootstrap peers and perform an initial lookup for this node ID.

        :return: The closest nodes discovered during bootstrap.
        """
        return await self._dht.bootstrap()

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

        targetId = idFromPublicKey(targetPublicKey)
        while True:
            candidates = await self._dht.findContacts(targetId)
            foundTarget = next(
                (
                    node for node in candidates
                    if idFromPublicKey(
                        node.hashableEd25519PublicKey
                    ) == targetId
                ),
                None,
            )
            if foundTarget is not None:
                return foundTarget
            await asyncio.sleep(retryIntervalSeconds)

    async def begin(self) -> None:
        """
        Start the NodeDHT instance and bootstrap in the background.
        """
        await self._dht.begin()

    async def end(self) -> None:
        """
        Stop the NodeDHT instance and cancel pending RPC futures.
        """
        await self._dht.end()
