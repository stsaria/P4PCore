import os
import time
from collections import OrderedDict

from P4PCore.core.Net import Net
from P4PCore.core.abstract.NetHandler import NetHandler
from P4PCore.core.abstract.NetHandlerRegistry import NetHandlerRegistry
from P4PCore.core.protocol.Protocol import (
    FragmentPacketElementSize,
    PacketElementSize,
    PacketFlag,
    SOCKET_BUFFER,
)
from P4PCore.common.util.BytesCoverter import itob


class FragmentNet(NetHandler):
    """
    Send and receive payloads larger than one UDP datagram.

    FragmentNet is a lower-level network handler for a protocol that opts in
    to fragmentation. It reassembles received fragments and forwards complete
    payloads to its registered handlers. Non-fragment datagrams are ignored.

    Reassembly state is bounded so that unauthenticated senders cannot
    exhaust memory or evict legitimate fragments: the number of incomplete
    payloads, the total buffered bytes, the fragments and bytes per payload,
    and the incomplete payloads per source address are all capped, and
    incomplete payloads expire after a timeout. When a cap is reached, new
    fragments are dropped instead of evicting existing state.
    """
    def __init__(
        self,
        net:Net,
        registry:NetHandlerRegistry | None = None,
        fragmentsMaxSize:int = 1000,
        fragmentsTimeoutSeconds:float = 30,
        maxFragmentsPerPayload:int = 256,
        maxPayloadSize:int = 256 * 1024,
        maxPendingPerAddress:int = 16,
        maxPendingBytes:int = 8 * 1024 * 1024
    ) -> None:
        """
        Initialize a FragmentNet instance.

        :param net: The underlying Net instance to use for sending and receiving datagrams.
        :param registry: An optional NetHandlerRegistry to register this FragmentNet instance with.
        :param fragmentsMaxSize: The maximum number of incomplete payloads kept for reassembly. Defaults to 1000.
        :param fragmentsTimeoutSeconds: The time in seconds after which incomplete payloads are discarded. Defaults to 30 seconds.
        :param maxFragmentsPerPayload: The maximum number of fragments one payload may consist of. Defaults to 256.
        :param maxPayloadSize: The maximum reassembled payload size in bytes. Defaults to 256 KiB.
        :param maxPendingPerAddress: The maximum number of incomplete payloads kept per source address. Defaults to 16.
        :param maxPendingBytes: The maximum total bytes buffered across all incomplete payloads. Defaults to 8 MiB.
        :raises ValueError: If any limit is less than or equal to 0.
        :raises Exception: If the FragmentNet instance cannot be registered with the provided NetHandlerRegistry.
        """
        if fragmentsMaxSize <= 0:
            raise ValueError("fragmentsMaxSize > 0")
        elif fragmentsTimeoutSeconds <= 0:
            raise ValueError("fragmentsTimeoutSeconds > 0")
        elif maxFragmentsPerPayload <= 0:
            raise ValueError("maxFragmentsPerPayload > 0")
        elif maxPayloadSize <= 0:
            raise ValueError("maxPayloadSize > 0")
        elif maxPendingPerAddress <= 0:
            raise ValueError("maxPendingPerAddress > 0")
        elif maxPendingBytes <= 0:
            raise ValueError("maxPendingBytes > 0")

        self._net:Net = net
        self._handlers:set[NetHandler] = set()
        self._fragmentsMaxSize:int = fragmentsMaxSize
        self._fragmentsTimeoutSeconds:float = fragmentsTimeoutSeconds
        self._maxFragmentsPerPayload:int = maxFragmentsPerPayload
        self._maxPayloadSize:int = maxPayloadSize
        self._maxPendingPerAddress:int = maxPendingPerAddress
        self._maxPendingBytes:int = maxPendingBytes
        self._pendingFragments:OrderedDict[
            tuple[tuple[str, int], bytes],
            tuple[int, dict[int, bytes], int, float]
        ] = OrderedDict()
        self._pendingCountByAddress:dict[tuple[str, int], int] = {}
        self._pendingBytes:int = 0

        if registry is not None and not registry.registerHandler(self):
            raise Exception("Cannot register for NetHandler.")

    def registerHandler(self, handler:NetHandler) -> bool:
        """
        Register a handler to receive reassembled payloads.

        :param handler: The handler to register.
        :return: True if registered, False if it was already registered.
        """
        if handler in self._handlers:
            return False
        self._handlers.add(handler)
        return True

    @property
    def _fragmentPayloadSize(self) -> int:
        return (
            SOCKET_BUFFER
            - len(self._net.magic)
            - FragmentPacketElementSize.HEADER
        )

    def sendTo(self, data:bytes, addr:tuple[str, int]) -> bool:
        """
        Send a payload to the given address, fragmenting it if it does not
        fit in one datagram. The receiving FragmentNet reassembles it and
        forwards it to its registered handlers.

        :param data: The payload to send. May be empty.
        :param addr: The address to send the payload to.
        :return: True if every fragment was sent, False if the payload
            exceeds the configured limits or a fragment could not be sent.
            Fragments already sent are not recalled on failure.
        """
        fragmentPayloadSize = self._fragmentPayloadSize
        fragmentCount = max(1, (len(data) + fragmentPayloadSize - 1) // fragmentPayloadSize)
        if (
            fragmentCount > self._maxFragmentsPerPayload
            or len(data) > self._maxPayloadSize
            or fragmentCount > (1 << (FragmentPacketElementSize.FRAGMENT_TOTAL * 8)) - 1
        ):
            return False

        fragmentId = os.urandom(FragmentPacketElementSize.FRAGMENT_ID)
        totalB = fragmentCount.to_bytes(FragmentPacketElementSize.FRAGMENT_TOTAL, "big")
        for index in range(fragmentCount):
            start = index * fragmentPayloadSize
            fragment = (
                itob(PacketFlag.FRAGMENT, PacketElementSize.PACKET_FLAG)
                + fragmentId
                + index.to_bytes(FragmentPacketElementSize.FRAGMENT_INDEX, "big")
                + totalB
                + data[start:start + fragmentPayloadSize]
            )
            if not self._net.sendTo(fragment, addr):
                return False
        return True

    async def handle(self, data:bytes, addr:tuple[str, int]) -> None:
        """
        Handle one received datagram. Fragment datagrams are reassembled
        and complete payloads are forwarded to the registered handlers;
        anything else is ignored.

        :param data: The received datagram without the magic bytes.
        :param addr: The source address of the datagram.
        """
        if not data.startswith(itob(PacketFlag.FRAGMENT, PacketElementSize.PACKET_FLAG)):
            return

        reassembled = self._reassemble(data, addr)
        if reassembled is None:
            return

        for handler in self._handlers:
            await handler.handle(reassembled, addr)

    def _dropPending(self, key:tuple[tuple[str, int], bytes]) -> None:
        state = self._pendingFragments.pop(key, None)
        if state is None:
            return
        self._pendingBytes -= state[2]
        address = key[0]
        remaining = self._pendingCountByAddress.get(address, 1) - 1
        if remaining > 0:
            self._pendingCountByAddress[address] = remaining
        else:
            self._pendingCountByAddress.pop(address, None)

    def _expirePending(self, now:float) -> None:
        while self._pendingFragments:
            key, state = next(iter(self._pendingFragments.items()))
            if state[3] > now:
                return
            self._dropPending(key)

    def _reassemble(
        self,
        data:bytes,
        addr:tuple[str, int]
    ) -> bytes | None:
        if len(data) < FragmentPacketElementSize.HEADER:
            return None

        fragmentIdEnd = PacketElementSize.PACKET_FLAG + FragmentPacketElementSize.FRAGMENT_ID
        indexEnd = fragmentIdEnd + FragmentPacketElementSize.FRAGMENT_INDEX
        totalEnd = indexEnd + FragmentPacketElementSize.FRAGMENT_TOTAL

        fragmentId = data[PacketElementSize.PACKET_FLAG:fragmentIdEnd]
        index = int.from_bytes(data[fragmentIdEnd:indexEnd], "big")
        total = int.from_bytes(data[indexEnd:totalEnd], "big")
        fragmentData = data[totalEnd:]

        if total == 0 or total > self._maxFragmentsPerPayload or index >= total:
            return None
        if len(fragmentData) > self._fragmentPayloadSize:
            return None
        if index < total - 1 and len(fragmentData) != self._fragmentPayloadSize:
            return None
        if total == 1:
            return fragmentData if len(fragmentData) <= self._maxPayloadSize else None
        if not fragmentData:
            return None

        now = time.monotonic()
        self._expirePending(now)

        key = (addr, fragmentId)
        state = self._pendingFragments.get(key)
        if state is None:
            if (
                len(self._pendingFragments) >= self._fragmentsMaxSize
                or self._pendingCountByAddress.get(addr, 0) >= self._maxPendingPerAddress
                or self._pendingBytes + len(fragmentData) > self._maxPendingBytes
            ):
                return None
            state = (total, {}, 0, now + self._fragmentsTimeoutSeconds)
            self._pendingFragments[key] = state
            self._pendingCountByAddress[addr] = self._pendingCountByAddress.get(addr, 0) + 1
        elif state[0] != total:
            return None

        fragments = state[1]
        if index in fragments:
            return None
        if (
            state[2] + len(fragmentData) > self._maxPayloadSize
            or self._pendingBytes + len(fragmentData) > self._maxPendingBytes
        ):
            return None

        fragments[index] = fragmentData
        self._pendingFragments[key] = (
            state[0], fragments, state[2] + len(fragmentData), state[3]
        )
        self._pendingBytes += len(fragmentData)

        if len(fragments) != total:
            return None

        reassembled = b"".join(fragments[i] for i in range(total))
        self._dropPending(key)
        return reassembled
