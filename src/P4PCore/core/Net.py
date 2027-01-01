from __future__ import annotations
import asyncio
from asyncio import DatagramTransport, DatagramProtocol, Task
from collections import deque
from collections.abc import Callable
import os
import warnings
from socket import AF_INET, AF_INET6, IPPROTO_IPV6, IPV6_V6ONLY, SOCK_DGRAM
import socket

from P4PCore.common.abstract.HasLoop import HasLoop
from P4PCore.core.abstract.NetHandler import NetHandler
from P4PCore.core.abstract.NetHandlerRegistry import NetHandlerRegistry
from P4PCore.core.event.NetOccurredUnhandledExceptionEvent import NetOccurredUnhandledExceptionEvent
from P4PCore.common.manager.Events import Events
from P4PCore.core.protocol.Protocol import SOCKET_BUFFER
from P4PCore.core.protocol.Protocol import (
    DATAGRAM_FRAGMENT_HEADER_SIZE,
    DATAGRAM_FRAGMENT_ID_SIZE,
    DATAGRAM_FRAGMENT_INDEX_SIZE,
    DATAGRAM_FRAGMENT_MARKER,
    DATAGRAM_FRAGMENT_MARKER_SIZE,
    DATAGRAM_FRAGMENT_TOTAL_SIZE,
)
from cachetools import TTLCache

class _NetServerProtocol(DatagramProtocol):
    def __init__(self, net:Net, magic:bytes):
        self._net:Net = net
        self._magic:bytes = magic
        self.transport:DatagramTransport | None = None
    def connection_made(self, transport:DatagramTransport):
        self.transport = transport
    def datagram_received(self, data:bytes, addr:tuple[str, int]) -> None:
        if len(data) > SOCKET_BUFFER:
            return
        elif data[:len(self._magic)] != self._magic:
            return
        self._net._onDatagram(
            data[len(self._magic):],
            addr,
            asyncio.get_running_loop().time()
        )

class Net(NetHandlerRegistry, HasLoop):
    """
    Manage UDP socket setup, packet dispatch, and network lifecycle for the project.

    Received datagrams are dispatched directly: datagram_received appends to an
    internal deque and a single dispatcher coroutine drains it sequentially,
    calling each handler in turn. There is no intermediate asyncio.Queue and no
    pool of worker tasks, so per-packet overhead is one deque append plus the
    handler calls themselves, and packets are handled in arrival order.

    When reusePort is enabled, both sockets are bound with SO_REUSEPORT so
    that multiple processes can share the same listening port and the kernel
    load-balances incoming datagrams between them (per remote address). This
    requires an explicit non-zero listening port.
    """
    def __init__(
        self,
        events:Events,
        magic:bytes,
        v4ListeningAddr:tuple[str, int] | None = ("0.0.0.0", 0),
        v6ListeningAddr:tuple[str, int] | None = ("::", 0),
        reusePort:bool = False,
        rcvBufBytes:int = 4 * 1024 * 1024
    ) -> None:
        """
        Initialize a network instance with its event manager and handler registry.
        :param events: The event manager used to emit network exceptions and other events.
        :param magic: A byte string representing the packet flag.
        :param v4ListeningAddr: The IPv4 address for listening packets.
        :param v6ListeningAddr: The IPv6 address for listening packets.
        :param reusePort: Bind with SO_REUSEPORT to share the listening port
            between processes. Requires non-zero listening ports.
        :param rcvBufBytes: Receive-buffer size requested with SO_RCVBUF.
        """
        if rcvBufBytes <= 0:
            raise ValueError("rcvBufBytes > 0")
        self._events:Events = events
        self._magic:bytes = magic

        self._handlers:set[NetHandler] = set()

        self._protocolV4:_NetServerProtocol = None
        self._protocolV6:_NetServerProtocol = None

        self._v4ListeningAddr:tuple[str, int] | None = v4ListeningAddr
        self._v6ListeningAddr:tuple[str, int] | None = v6ListeningAddr
        self._reusePort:bool = reusePort
        self._rcvBufBytes:int = rcvBufBytes
        self._packetInterceptor:Callable[[bytes, tuple[str, int]], bool] | None = None
        self._pendingDatagrams:deque[tuple[bytes, tuple[str, int], float]] = deque()
        self._dispatchTask:Task[None] | None = None
        self._pendingFragments:TTLCache[
            tuple[tuple[str, int], bytes],
            tuple[int, dict[int, bytes]]
        ] = TTLCache(maxsize=1000, ttl=30)
    @property
    def packetInterceptor(self) -> Callable[[bytes, tuple[str, int]], bool] | None:
        """Optional hook called for every received datagram before local
        dispatch. If it returns True, the datagram is consumed and is not
        dispatched to the local handlers."""
        return self._packetInterceptor
    @packetInterceptor.setter
    def packetInterceptor(self, packetInterceptor:Callable[[bytes, tuple[str, int]], bool] | None) -> None:
        self._packetInterceptor = packetInterceptor
    @property
    def reusePort(self) -> bool:
        """Whether the listening sockets are bound with SO_REUSEPORT."""
        return self._reusePort
    @reusePort.setter
    def reusePort(self, reusePort:bool) -> None:
        self._reusePort = reusePort
    @property
    def rcvBufBytes(self) -> int:
        """Receive-buffer size requested with SO_RCVBUF."""
        return self._rcvBufBytes
    @rcvBufBytes.setter
    def rcvBufBytes(self, rcvBufBytes:int) -> None:
        if rcvBufBytes <= 0:
            raise ValueError("rcvBufBytes > 0")
        self._rcvBufBytes = rcvBufBytes
        for protocol in (self._protocolV4, self._protocolV6):
            if protocol is not None and protocol.transport is not None:
                self._setRcvBuf(protocol.transport)
    def registerHandler(self, handler:NetHandler) -> bool:
        """
        Register a network handler to receive incoming packets.
        :param handler: The handler instance to register.
        :return: True if the handler was added successfully; otherwise False.
        """
        if handler in self._handlers:
            return False
        self._handlers.add(handler)
        return True
    def sendTo(self, data:bytes, addr:tuple[str, int]) -> bool:
        """
        Send bytes to the specified address.
        :param data: The packet payload to send.
        :param addr: The destination IPv4 or IPv6 address tuple.
        :return: True if the packet was sent successfully; otherwise False.
        """
        if not (p := (self._protocolV6 if ':' in addr[0] else self._protocolV4)):
            return False
        elif not (t := p.transport):
            return False

        if len(self._magic) + len(data) <= SOCKET_BUFFER:
            t.sendto(self._magic + data, addr)
            return True

        fragmentPayloadSize = (
            SOCKET_BUFFER
            - len(self._magic)
            - DATAGRAM_FRAGMENT_HEADER_SIZE
        )
        fragmentCount = (
            len(data) + fragmentPayloadSize - 1
        ) // fragmentPayloadSize
        if fragmentCount > (1 << (DATAGRAM_FRAGMENT_TOTAL_SIZE * 8)) - 1:
            return False

        fragmentId = os.urandom(DATAGRAM_FRAGMENT_ID_SIZE)
        totalB = fragmentCount.to_bytes(DATAGRAM_FRAGMENT_TOTAL_SIZE, "big")
        for index, start in enumerate(range(0, len(data), fragmentPayloadSize)):
            fragment = (
                DATAGRAM_FRAGMENT_MARKER
                + fragmentId
                + index.to_bytes(DATAGRAM_FRAGMENT_INDEX_SIZE, "big")
                + totalB
                + data[start:start + fragmentPayloadSize]
            )
            t.sendto(self._magic + fragment, addr)
        return True

    def isRunning(self) -> bool:
        """
        Determine whether the network server is currently running.
        """
        v4Running = v4T.is_closing() is False if ((v4 := self._protocolV4) and (v4T := v4.transport)) else False
        v6Running = v6T.is_closing() is False if ((v6 := self._protocolV6) and (v6T := v6.transport)) else False
        return v4Running or v6Running

    def _setRcvBuf(self, transport) -> None:
        sock = transport.get_extra_info('socket') if transport is not None else None
        if sock is not None:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, self._rcvBufBytes)

    def _makeSocket(self, family:int, addr:tuple[str, int]):
        sock = socket.socket(family, SOCK_DGRAM)
        if family == AF_INET6:
            sock.setsockopt(IPPROTO_IPV6, IPV6_V6ONLY, 1)
        if self._reusePort:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, self._rcvBufBytes)
        sock.bind(addr)
        sock.setblocking(False)
        return sock

    def _onDatagram(self, data:bytes, addr:tuple[str, int], recvedTime:float) -> None:
        if data.startswith(DATAGRAM_FRAGMENT_MARKER):
            if len(data) < DATAGRAM_FRAGMENT_HEADER_SIZE:
                return
            markerEnd = DATAGRAM_FRAGMENT_MARKER_SIZE
            fragmentIdEnd = markerEnd + DATAGRAM_FRAGMENT_ID_SIZE
            indexEnd = fragmentIdEnd + DATAGRAM_FRAGMENT_INDEX_SIZE
            totalEnd = indexEnd + DATAGRAM_FRAGMENT_TOTAL_SIZE

            fragmentId = data[markerEnd:fragmentIdEnd]
            index = int.from_bytes(data[fragmentIdEnd:indexEnd], "big")
            total = int.from_bytes(data[indexEnd:totalEnd], "big")
            fragmentData = data[totalEnd:]

            if total == 0 or index >= total or not fragmentData:
                return

            key = (addr, fragmentId)
            state = self._pendingFragments.get(key)
            if state is None:
                state = (total, {})
                self._pendingFragments[key] = state
            elif state[0] != total:
                return

            state[1][index] = fragmentData
            if len(state[1]) != total:
                return

            reassembled = b"".join(state[1][i] for i in range(total))
            del self._pendingFragments[key]
            data = reassembled

        if self._packetInterceptor is not None and self._packetInterceptor(data, addr):
            return
        self._pendingDatagrams.append((data, addr, recvedTime))
        if self._dispatchTask is None or self._dispatchTask.done():
            self._dispatchTask = asyncio.ensure_future(self._dispatchLoop())

    async def _dispatchLoop(self) -> None:
        while self._pendingDatagrams:
            data, addr, recvedTime = self._pendingDatagrams.popleft()
            for handler in self._handlers:
                try:
                    await handler.handle(data, addr)
                except Exception as e:
                    await self._events.triggerEvent(
                        NetOccurredUnhandledExceptionEvent(
                            e,
                            data,
                            addr,
                            recvedTime
                        )
                    )

    async def begin(self) -> None:
        """
        Start the network server on the configured IPv4 and IPv6 listening addresses.
        """
        if self._reusePort:
            for addr in (self._v4ListeningAddr, self._v6ListeningAddr):
                if addr is not None and addr[1] == 0:
                    raise ValueError("reusePort requires an explicit non-zero listening port.")
        loop = asyncio.get_running_loop()

        if self._v4ListeningAddr:
            if self._reusePort:
                sockV4 = self._makeSocket(AF_INET, self._v4ListeningAddr)
                transportV4, self._protocolV4 = await loop.create_datagram_endpoint(
                    lambda: _NetServerProtocol(self, self._magic),
                    sock=sockV4
                )
            else:
                transportV4, self._protocolV4 = await loop.create_datagram_endpoint(
                    lambda: _NetServerProtocol(self, self._magic),
                    local_addr=self._v4ListeningAddr
                )
            self._setRcvBuf(transportV4)
        if self._v6ListeningAddr:
            sockV6 = self._makeSocket(AF_INET6, self._v6ListeningAddr)
            transportV6, self._protocolV6 = await loop.create_datagram_endpoint(
                lambda: _NetServerProtocol(self, self._magic),
                sock=sockV6
            )
            self._setRcvBuf(transportV6)

    async def end(self) -> None:
        """
        Stop the network server and close both active transports.
        """
        if (v4 := self._protocolV4) and (v4T := v4.transport):
            v4T.close()
        if (v6 := self._protocolV6) and (v6T := v6.transport):
            v6T.close()
        if self._dispatchTask is not None:
            self._dispatchTask.cancel()
            try:
                await self._dispatchTask
            except asyncio.CancelledError:
                pass
            self._dispatchTask = None
        self._pendingDatagrams.clear()
