import pytest
import asyncio
import os
import socket

from P4PCore.P4PRunner import P4PRunner
from P4PCore.core.abstract.NetHandler import NetHandler
from P4PCore.core.Net import Net
from P4PCore.common.manager.Events import Events
from P4PCore.core.protocol.Protocol import PacketElementSize, PacketFlag
from P4PCore.common.util.BytesCoverter import itob

MAGIC = b"P4P5"

class TestNet:
    def testNetCreate(self):
        net = Net(Events(), MAGIC)
        assert net.isRunning() is False
        assert net.reusePort is False
        assert net.rcvBufBytes == 4 * 1024 * 1024

    def testRcvBufBytesProperty(self):
        net = Net(Events(), MAGIC, rcvBufBytes=1024)
        assert net.rcvBufBytes == 1024

        net.rcvBufBytes = 2048
        assert net.rcvBufBytes == 2048

    @pytest.mark.parametrize("rcvBufBytes", [0, -1])
    def testRcvBufBytesRejectsNonPositiveConstructorValue(self, rcvBufBytes):
        with pytest.raises(ValueError, match="rcvBufBytes > 0"):
            Net(Events(), MAGIC, rcvBufBytes=rcvBufBytes)

    @pytest.mark.parametrize("rcvBufBytes", [0, -1])
    def testRcvBufBytesRejectsNonPositivePropertyValue(self, rcvBufBytes):
        net = Net(Events(), MAGIC)

        with pytest.raises(ValueError, match="rcvBufBytes > 0"):
            net.rcvBufBytes = rcvBufBytes

        assert net.rcvBufBytes == 4 * 1024 * 1024

    @pytest.mark.asyncio
    async def testRcvBufBytesPropertyUpdatesRunningSockets(self):
        net = Net(
            Events(),
            MAGIC,
            v4ListeningAddr=("127.0.0.1", 0),
            v6ListeningAddr=None
        )
        updatedTransports = []
        net._setRcvBuf = updatedTransports.append

        try:
            await net.begin()
            updatedTransports.clear()
            net.rcvBufBytes = 65536

            assert net.rcvBufBytes == 65536
            assert updatedTransports == [net._protocolV4.transport]
        finally:
            await net.end()

    def testReusePortProperty(self):
        net = Net(Events(), MAGIC, reusePort=True)
        assert net.reusePort is True

        net.reusePort = False
        assert net.reusePort is False

    def testP4PRunnerDefaultsReusePortToFalse(self):
        runner = P4PRunner(
            netV4ListeningAddr=("127.0.0.1", 0),
            netV6ListeningAddr=None
        )
        assert runner.net.reusePort is False

    def testP4PRunnerPassesReusePortToNet(self):
        runner = P4PRunner(
            netV4ListeningAddr=("127.0.0.1", 0),
            netV6ListeningAddr=None,
            netReusePort=True
        )
        assert runner.net.reusePort is True

    def testP4PRunnerDefaultsRcvBufBytes(self):
        runner = P4PRunner(
            netV4ListeningAddr=("127.0.0.1", 0),
            netV6ListeningAddr=None
        )
        assert runner.net.rcvBufBytes == 4 * 1024 * 1024

    def testP4PRunnerPassesRcvBufBytesToNet(self):
        runner = P4PRunner(
            netV4ListeningAddr=("127.0.0.1", 0),
            netV6ListeningAddr=None,
            netRcvBufBytes=65536
        )
        assert runner.net.rcvBufBytes == 65536

    @pytest.mark.asyncio
    async def testReusePortRequiresExplicitListeningPort(self):
        net = Net(
            Events(),
            MAGIC,
            v4ListeningAddr=("127.0.0.1", 0),
            v6ListeningAddr=None,
            reusePort=True
        )

        with pytest.raises(ValueError, match="reusePort requires an explicit non-zero listening port"):
            await net.begin()

    @pytest.mark.asyncio
    @pytest.mark.skipif(
        not hasattr(socket, "SO_REUSEPORT"),
        reason="SO_REUSEPORT is unavailable on this platform"
    )
    async def testReusePortSocketOptionAllowsSharedListeningPort(self):
        reservation = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
        reservation.close()

        net1 = Net(
            Events(),
            MAGIC,
            v4ListeningAddr=("127.0.0.1", port),
            v6ListeningAddr=None,
            reusePort=True
        )
        net2 = Net(
            Events(),
            MAGIC,
            v4ListeningAddr=("127.0.0.1", port),
            v6ListeningAddr=None,
            reusePort=True
        )

        try:
            await net1.begin()
            await net2.begin()

            sock1 = net1._protocolV4.transport.get_extra_info("socket")
            sock2 = net2._protocolV4.transport.get_extra_info("socket")
            assert sock1.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT) == 1
            assert sock2.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT) == 1
        finally:
            await net1.end()
            await net2.end()

    @pytest.mark.asyncio
    async def testNetBeginAndEnd(self):
        net = Net(Events(), MAGIC)
        
        await net.begin()
        assert net.isRunning() is True
        
        await net.end()
        await asyncio.sleep(0.1)
        assert net.isRunning() is False

    @pytest.mark.asyncio
    async def testNetSendToWithoutStart(self):
        net = Net(Events(), MAGIC, ("127.0.0.1", 0), ("::1", 0))
        
        assert not (net.sendTo(b"test", ("127.0.0.1", 8080)) and net.sendTo(b"test", ("::1", 8080)))

    @pytest.mark.asyncio
    async def testNetSendToAfterStart(self):
        net = Net(Events(), MAGIC, ("127.0.0.1", 0), ("::1", 0))
        
        await net.begin()
        
        assert net.sendTo(b"test", ("127.0.0.1", 8080)) and net.sendTo(b"test", ("::1", 8080))
        
        await net.end()
        await asyncio.sleep(0.1)

class TestNetHandlerCommunication:
    @pytest.mark.asyncio
    async def testFullCommunication(self):
        net = Net(Events(), MAGIC)

        class TestNetHandler(NetHandler):
            def __init__(self):
                self.receivedData = []

            async def handle(self, data: bytes, _: tuple[str, int]) -> None:
                self.receivedData.append(data)
        handler = TestNetHandler()
        assert net.registerHandler(handler)

        await net.begin()
        await asyncio.sleep(0.1)
        assert net.isRunning()

        net2 = Net(Events(), MAGIC)
        await net2.begin()
        await asyncio.sleep(0.1)
        assert net2.isRunning()

        testData = b"Hello, Net!"

        addr = ("127.0.0.1", net._protocolV4.transport.get_extra_info("sockname")[1])
        assert net2.sendTo(testData, addr)
        await asyncio.sleep(0.1)
        assert len(handler.receivedData) == 1
        assert handler.receivedData[0] == testData

    @pytest.mark.asyncio
    async def testFragmentedCommunication(self):
        net = Net(Events(), MAGIC)

        class TestNetHandler(NetHandler):
            def __init__(self):
                self.receivedData = []

            async def handle(self, data: bytes, _: tuple[str, int]) -> None:
                self.receivedData.append(data)

        handler = TestNetHandler()
        net.registerHandler(handler)

        sender = Net(Events(), MAGIC)
        await net.begin()
        await sender.begin()

        try:
            testData = os.urandom(5000)
            addr = (
                "127.0.0.1",
                net._protocolV4.transport.get_extra_info("sockname")[1],
            )
            assert sender.sendTo(testData, addr)
            await asyncio.sleep(0.2)
            assert handler.receivedData == [testData]
        finally:
            await sender.end()
            await net.end()
