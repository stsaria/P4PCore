from __future__ import annotations

import asyncio
from asyncio import Event, Future, Task, TimeoutError
import os
import time
from uuid import UUID

from P4PCore.P4PRunner import P4PRunner
from P4PCore.common.abstract.HasLoop import HasLoop
from P4PCore.common.model.NodeIdentify import NodeIdentify
from P4PCore.core.abstract.NetHandler import NetHandler
from P4PCore.core.protocol.Protocol import PacketElementSize, PacketFlag
from P4PCore.common.util.BytesCoverter import itob
from P4PCore.plugin.base.dht.protocol.Protocol import DHTConstants, DHTPacketType
from P4PCore.plugin.base.dht.util.DHTConverter import (
    bucketIndex,
    hashKey,
    idFromPublicKey,
    xorDistance,
)
from P4PCore.plugin.append.nodeDht.util.NodeIdentifyConverter import (
    bytesToNodeIdentify,
    nodeIdentifyToBytes,
)

_DEFAULT_RPC_TIMEOUT_SECONDS = 2.0
_DEFAULT_VALUE_TTL_SECONDS = 3600.0
_DEFAULT_MAX_VALUE_BYTES = 4096
_MAX_LOOKUPS_WITHOUT_PROGRESS = 2
_DISTANCE_SENTINEL = 1 << DHTConstants.ID_BITS
_UNASSIGNED_LOCAL_PORT = 0


class DHT(NetHandler, HasLoop):
    """
    Provide a Kademlia-style distributed hash table for arbitrary data.

    Values are stored and looked up by arbitrary keys. IDs are
    SHA-256 hashes of Ed25519 public keys, and distance is calculated
    from the XOR of two 32-byte IDs. For contact discovery on top of this
    table, see NodeDHT.
    """

    def __init__(
        self,
        runner:P4PRunner,
        uuidFlag:UUID,
        bootstrapAddrs:set[tuple[str, int]] | None = None,
        bucketSize:int = DHTConstants.BUCKET_SIZE,
        alpha:int = DHTConstants.ALPHA,
        rpcTimeoutSeconds:float = _DEFAULT_RPC_TIMEOUT_SECONDS,
        valueTTLSeconds:float = _DEFAULT_VALUE_TTL_SECONDS,
        maxValueBytes:int = _DEFAULT_MAX_VALUE_BYTES,
    ) -> None:
        """
        Create a DHT instance.

        :param runner: The P4PRunner instance used for networking and cryptographic identity.
        :param uuidFlag: A UUID flag to identify the DHT in the network.
        :param bootstrapAddrs: Initial peer addresses used to join the DHT.
        :param bucketSize: Maximum number of contacts retained in a routing-table bucket (> 0).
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
        self._uuidFlag = uuidFlag
        self._bucketSize = bucketSize
        self._alpha = alpha
        self._rpcTimeoutSeconds = rpcTimeoutSeconds
        self._valueTTLSeconds = valueTTLSeconds
        self._maxValueBytes = maxValueBytes
        self._bootstrapAddrs = set(bootstrapAddrs or ())

        self._localId = idFromPublicKey(runner.signer.publicKey)
        self._routingTable: dict[int, list[NodeIdentify]] = {}
        self._storage: dict[bytes, tuple[bytes, float]] = {}
        self._pending: dict[bytes, Future] = {}
        self._bootstrapTask: Task | None = None
        self._endEvent = Event()
        self._logger = runner.getLogger(__name__)

        if not runner.userNet.registerHandler(self._uuidFlag.bytes, self):
            raise Exception("Failed to register the DHT handler")
        if not runner.fragmentNet.registerHandler(self):
            raise Exception("Failed to register the DHT fragment handler")

    @property
    def localId(self) -> bytes:
        """Return the local 32-byte DHT ID."""
        return self._localId

    @property
    def routingTable(self) -> dict[int, list[NodeIdentify]]:
        """Return a copy of the routing table grouped by Kademlia bucket index."""
        return {
            bucket: list(contacts)
            for bucket, contacts in self._routingTable.items()
        }

    def addContact(self, contact:NodeIdentify) -> bool:
        """
        Add a verified contact to the routing table.

        :param contact: The verified contact identity to add as a contact.
        :return: True if the contact was added or moved to the tail of its bucket.
        """
        if not (contact.ip and contact.port):
            return False
        if contact.publicKey.publicKeyBytes == self._runner.signer.publicKey.publicKeyBytes:
            return False

        previous = {
            storedContact.addr: storedContact
            for bucket in self._routingTable.values()
            for storedContact in bucket
        }
        self._touchContact(contact)
        bucket = self._routingTable.get(self._bucketIndex(contact), [])
        return contact in bucket or contact.addr in previous

    def removeContact(self, contact:NodeIdentify) -> bool:
        """
        Remove a contact from the routing table.

        :param contact: The contact identity to remove.
        :return: True if the contact was removed.
        """
        removed = False
        for bucketIndex, bucket in list(self._routingTable.items()):
            if contact in bucket:
                bucket.remove(contact)
                removed = True
            if not bucket:
                self._routingTable.pop(bucketIndex, None)
        return removed

    def _bucketIndex(self, contact:NodeIdentify) -> int:
        """
        Return the routing-table bucket index for a contact.
        
        :param contact: The contact to find the bucket for.
        :return: The bucket index (0-255) or 0 if the contact is the local peer.
        """
        contactId = idFromPublicKey(contact.publicKey)
        return bucketIndex(contactId, self._localId)

    def _touchContact(self, contact:NodeIdentify) -> None:
        if not (contact.ip and contact.port):
            return
        if contact.publicKey.publicKeyBytes == self._runner.signer.publicKey.publicKeyBytes:
            return

        bucketIndex = self._bucketIndex(contact)
        bucket = self._routingTable.setdefault(bucketIndex, [])
        if contact in bucket:
            bucket.remove(contact)
            bucket.append(contact)
        elif len(bucket) < self._bucketSize:
            bucket.append(contact)
        else:
            oldest = bucket[0]
            self._routingTable[bucketIndex].insert(0, oldest)
            self._routingTable[bucketIndex].pop()

    def _localContact(self) -> NodeIdentify:
        localPort = _UNASSIGNED_LOCAL_PORT
        if transport := self._runner.net._protocolV4.transport:
            localPort = transport.get_extra_info("sockname")[1]
        return NodeIdentify(
            ip="",
            port=localPort,
            publicKey=self._runner.signer.publicKey,
        )

    def _send(self, payload:bytes, addr:tuple[str, int]) -> bool:
        return self._runner.fragmentNet.sendTo(
            itob(PacketFlag.USER, PacketElementSize.PACKET_FLAG)
            +self._uuidFlag.bytes
            +payload,
            addr,
        )

    def _makeRPC(self, packetType:DHTPacketType, rpcID:bytes, target:bytes = b"", extra:bytes = b"") -> bytes:
        sender = nodeIdentifyToBytes(self._localContact())
        return (
            itob(packetType, DHTConstants.PACKET_TYPE_SIZE)
            +rpcID
            +sender
            +target
            +extra
        )

    def _senderContact(self, contactBytes:bytes, addr:tuple[str, int]) -> NodeIdentify | None:
        contact = bytesToNodeIdentify(contactBytes)
        if contact is None:
            return None
        if not (contact.ip and contact.port):
            contact = NodeIdentify(
                ip=addr[0],
                port=addr[1],
                publicKey=contact.publicKey,
            )
        return contact

    async def handle(self, data:bytes, addr:tuple[str, int]) -> None:
        fullPacketHeader = (
            itob(PacketFlag.USER, PacketElementSize.PACKET_FLAG)
            +self._uuidFlag.bytes
        )
        if data.startswith(fullPacketHeader):
            data = data[len(fullPacketHeader):]

        rpcHeaderSize = DHTConstants.PACKET_TYPE_SIZE+DHTConstants.RPC_ID_SIZE
        if len(data) < rpcHeaderSize:
            return

        packetType = DHTPacketType(int.from_bytes(
            data[:DHTConstants.PACKET_TYPE_SIZE],
            "big",
        ))
        rpcID = data[DHTConstants.PACKET_TYPE_SIZE:rpcHeaderSize]
        offset = rpcHeaderSize
        contactSize = len(nodeIdentifyToBytes(
            NodeIdentify(
                ip="",
                port=_UNASSIGNED_LOCAL_PORT,
                publicKey=self._runner.signer.publicKey,
            )
        ))

        if len(data) < offset+contactSize:
            return
        sender = self._senderContact(data[offset:offset+contactSize], addr)
        if sender is None:
            return
        offset += contactSize
        self._touchContact(sender)

        if packetType == DHTPacketType.PING:
            self._send(self._makeRPC(DHTPacketType.PONG, rpcID), addr)
        elif packetType == DHTPacketType.PONG:
            if future := self._pending.pop(rpcID, None):
                if not future.done():
                    future.set_result((sender, None, []))
        elif packetType == DHTPacketType.FIND_CONTACT:
            if len(data) != offset+DHTConstants.ID_SIZE:
                return
            target = data[offset:offset+DHTConstants.ID_SIZE]
            contacts = self.findClosestContacts(target)
            contactsData = b"".join(nodeIdentifyToBytes(contact) for contact in contacts)
            extra = itob(len(contacts), DHTConstants.CONTACT_COUNT_SIZE)+contactsData
            self._send(
                self._makeRPC(DHTPacketType.FIND_CONTACT_RESPONSE, rpcID, extra=extra),
                addr,
            )
        elif packetType == DHTPacketType.FIND_CONTACT_RESPONSE:
            await self._resolveLookupResponse(rpcID, sender, data[offset:], returnValue=False)
        elif packetType == DHTPacketType.FIND_VALUE:
            if len(data) != offset+DHTConstants.ID_SIZE:
                return
            key = data[offset:offset+DHTConstants.ID_SIZE]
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
            contacts = self.findClosestContacts(key)
            extra += (
                itob(len(contacts), DHTConstants.CONTACT_COUNT_SIZE)
                +b"".join(nodeIdentifyToBytes(contact) for contact in contacts)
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
                +DHTConstants.ID_SIZE
                +DHTConstants.STORE_METADATA_SIZE
            ):
                return
            keyEnd = offset+DHTConstants.ID_SIZE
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
                valueHeaderSize+valueLength+DHTConstants.CONTACT_COUNT_SIZE
            ):
                future.set_result((sender, None, []))
                return
            valueEnd = valueHeaderSize+valueLength
            value = payload[valueHeaderSize:valueEnd]
            contactCountEnd = valueEnd+DHTConstants.CONTACT_COUNT_SIZE
            contactCount = int.from_bytes(payload[valueEnd:contactCountEnd], "big")
            contactsData = payload[contactCountEnd:]
        else:
            if len(payload) < DHTConstants.CONTACT_COUNT_SIZE:
                future.set_result((sender, None, []))
                return
            found = False
            value = None
            contactCountEnd = DHTConstants.CONTACT_COUNT_SIZE
            contactCount = int.from_bytes(payload[:contactCountEnd], "big")
            contactsData = payload[contactCountEnd:]

        contacts = self._decodeContacts(contactsData, contactCount)
        for contact in contacts:
            self._touchContact(contact)
        future.set_result((sender, value if found else None, contacts))

    def _decodeContacts(self, data:bytes,count: int) -> list[NodeIdentify]:
        contactSize = len(nodeIdentifyToBytes(
            NodeIdentify(
                ip="",
                port=_UNASSIGNED_LOCAL_PORT,
                publicKey=self._runner.signer.publicKey,
            )
        ))
        contacts: list[NodeIdentify] = []
        for index in range(count):
            start = index * contactSize
            if start+contactSize > len(data):
                break
            contact = bytesToNodeIdentify(data[start:start+contactSize])
            if contact is not None and contact.ip and contact.port:
                contacts.append(contact)
        return contacts

    def findClosestContacts(self, target: bytes) -> list[NodeIdentify]:
        """
        Return the locally known contacts closest to a target ID.

        :param target: 32-byte target ID.
        :return: At most bucketSize contacts ordered by XOR distance.
        """
        allContacts: dict[tuple[str, int], NodeIdentify] = {}
        for bucket in self._routingTable.values():
            for contact in bucket:
                allContacts[contact.addr] = contact
        return sorted(
            allContacts.values(),
            key=lambda contact: xorDistance(
                target,
                idFromPublicKey(contact.publicKey),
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
            sender, value, contacts = await asyncio.wait_for(
                future,
                timeout=self._rpcTimeoutSeconds,
            )
            return sender, value, contacts
        except TimeoutError:
            return None, None, []
        finally:
            self._pending.pop(rpcID, None)

    async def ping(self, addr:tuple[str, int]) -> bool:
        """
        Check whether a peer responds to a DHT PING RPC.

        :param addr: Peer network address.
        :return: True if a PONG response was received; otherwise False.
        """
        sender, _, _ = await self._rpcLookup(DHTPacketType.PING, addr, b"")
        return sender is not None

    async def bootstrap(self) -> list[NodeIdentify]:
        """
        Ping bootstrap peers and perform an initial lookup for the local ID.

        :return: The closest contacts discovered during bootstrap.
        """
        seeds = [
            NodeIdentify(
                ip=ip,
                port=port,
                publicKey=self._runner.signer.publicKey,
            )
            for ip, port in self._bootstrapAddrs
        ]
        seedContacts = await asyncio.gather(
            *(self.ping(seed.addr) for seed in seeds)
        )
        _ = seedContacts
        return await self.findContacts(self._localId)

    async def findContacts(self, target:bytes) -> list[NodeIdentify]:
        """
        Iteratively find contacts closest to a target through parallel DHT RPCs.

        :param target: Arbitrary target key or 32-byte ID.
        :return: Closest known contacts ordered by XOR distance.
        """
        target = hashKey(target)
        candidates = {
            contact.addr: contact
            for contact in (
                list(self.findClosestContacts(target))
                +[
                    NodeIdentify(
                        ip=ip,
                        port=port,
                        publicKey=self._runner.signer.publicKey,
                    )
                    for ip, port in self._bootstrapAddrs
                ]
            )
        }
        contacted: set[tuple[str, int]] = set()
        queriedWithoutProgress = 0

        while True:
            available = [
                contact
                for contact in candidates.values()
                if contact.addr not in contacted
            ]
            available.sort(
                key=lambda contact: xorDistance(
                    target,
                    idFromPublicKey(contact.publicKey),
                )
            )
            batch = available[:self._alpha]
            if not batch:
                break

            before = min(
                (
                    xorDistance(
                        target,
                        idFromPublicKey(contact.publicKey),
                    )
                    for contact in candidates.values()
                ),
                default=_DISTANCE_SENTINEL,
            )
            results = await asyncio.gather(*(
                self._rpcLookup(DHTPacketType.FIND_CONTACT, contact.addr, target)
                for contact in batch
            ))
            for contact in batch:
                contacted.add(contact.addr)

            for sender, _, contacts in results:
                if sender is not None:
                    candidates[sender.addr] = sender
                    self._touchContact(sender)
                for foundContact in contacts:
                    candidates[foundContact.addr] = foundContact
                    self._touchContact(foundContact)

            after = min(
                (
                    xorDistance(
                        target,
                        idFromPublicKey(contact.publicKey),
                    )
                    for contact in candidates.values()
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
            key=lambda contact: xorDistance(
                target,
                idFromPublicKey(contact.publicKey),
            ),
        )
        return result[:self._bucketSize]

    async def findValue(self, key:bytes) -> bytes | None:
        """
        Search the DHT for a value associated with a key.

        :param key: Arbitrary key or 32-byte DHT key.
        :return: The stored value if found; otherwise None.
        """
        key = hashKey(key)
        candidates = {
            contact.addr: contact
            for contact in self.findClosestContacts(key)
        }
        candidates.update({
            (ip, port): NodeIdentify(
                ip=ip,
                port=port,
                publicKey=self._runner.signer.publicKey,
            )
            for ip, port in self._bootstrapAddrs
        })
        contacted: set[tuple[str, int]] = set()

        while True:
            batch = sorted(
                (
                    contact for contact in candidates.values()
                    if contact.addr not in contacted
                ),
                key=lambda contact: xorDistance(
                    key,
                    idFromPublicKey(contact.publicKey),
                ),
            )[:self._alpha]
            if not batch:
                break

            results = await asyncio.gather(*(
                self._rpcLookup(DHTPacketType.FIND_VALUE, contact.addr, key)
                for contact in batch
            ))
            for contact in batch:
                contacted.add(contact.addr)
            for sender, value, contacts in results:
                if value is not None:
                    return value
                if sender is not None:
                    candidates[sender.addr] = sender
                    self._touchContact(sender)
                for foundContact in contacts:
                    candidates[foundContact.addr] = foundContact
                    self._touchContact(foundContact)
            if len(contacted) >= self._bucketSize:
                break

        return None

    async def store(self, key:bytes, value:bytes, ttlSeconds:float | None = None) -> bool:
        """
        Store a value locally and replicate it to the closest known contacts.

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
        closest = await self.findContacts(key)
        if not closest:
            closest = [
                NodeIdentify(
                    ip=ip,
                    port=port,
                    publicKey=self._runner.signer.publicKey,
                )
                for ip, port in self._bootstrapAddrs
            ]

        extra = (
            itob(int(ttl), DHTConstants.TTL_SIZE)
            +itob(len(value), DHTConstants.VALUE_LENGTH_SIZE)
            +value
        )
        results = await asyncio.gather(*(
            self._rpcLookup(DHTPacketType.STORE, contact.addr, key, extra)
            for contact in closest[:self._bucketSize]
        ))
        return any(sender is not None for sender, _, _ in results)

    async def begin(self) -> None:
        """
        Start the DHT instance and bootstrap in the background.
        """
        self._endEvent.clear()
        if (
            self._bootstrapAddrs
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
