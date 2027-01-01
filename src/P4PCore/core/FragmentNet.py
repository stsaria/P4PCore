import os

from cachetools import TTLCache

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
    """
    def __init__(
        self,
        net:Net,
        registry:NetHandlerRegistry | None = None,
        fragmentsMaxSize:int = 1000,
        fragmentsTimeoutSeconds:float = 30
    ) -> None:
        if fragmentsMaxSize <= 0:
            raise ValueError("fragmentsMaxSize > 0")
        elif fragmentsTimeoutSeconds <= 0:
            raise ValueError("fragmentsTimeoutSeconds > 0")

        self._net:Net = net
        self._handlers:set[NetHandler] = set()
        self._pendingFragments:TTLCache[
            tuple[tuple[str, int], bytes],
            tuple[int, dict[int, bytes]]
        ] = TTLCache(maxsize=fragmentsMaxSize, ttl=fragmentsTimeoutSeconds)

        if registry is not None and not registry.registerHandler(self):
            raise Exception("Cannot register for NetHandler.")

    def registerHandler(self, handler:NetHandler) -> bool:
        if handler in self._handlers:
            return False
        self._handlers.add(handler)
        return True

    def sendTo(self, data:bytes, addr:tuple[str, int]) -> bool:
        fragmentPayloadSize = (
            SOCKET_BUFFER
            - len(self._net.magic)
            - FragmentPacketElementSize.HEADER
        )
        fragmentCount = (
            len(data) + fragmentPayloadSize - 1
        ) // fragmentPayloadSize
        if fragmentCount > (1 << (FragmentPacketElementSize.FRAGMENT_TOTAL * 8)) - 1:
            return False

        fragmentId = os.urandom(FragmentPacketElementSize.FRAGMENT_ID)
        totalB = fragmentCount.to_bytes(FragmentPacketElementSize.FRAGMENT_TOTAL, "big")
        for index, start in enumerate(range(0, len(data), fragmentPayloadSize)):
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
        if not data.startswith(itob(PacketFlag.FRAGMENT, PacketElementSize.PACKET_FLAG)):
            return

        data = self._reassemble(data, addr)
        if data is None:
            return

        for handler in self._handlers:
            await handler.handle(data, addr)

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

        if total == 0 or index >= total or not fragmentData:
            return None

        key = (addr, fragmentId)
        state = self._pendingFragments.get(key)
        if state is None:
            state = (total, {})
            self._pendingFragments[key] = state
        elif state[0] != total:
            return None

        state[1][index] = fragmentData
        if len(state[1]) != total:
            return None

        reassembled = b"".join(state[1][i] for i in range(total))
        del self._pendingFragments[key]
        return reassembled
