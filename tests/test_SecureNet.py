from uuid import uuid4

from P4PCore.P4PRunner import P4PRunner
from P4PCore.core.abstract.NetHandler import NetHandler

from P4PCore.common.model.NodeIdentify import NodeIdentify
from P4PCore.core.protocol.Protocol import SOCKET_BUFFER
import pytest
import asyncio

class TestSecureNet:
    def testSecureNetRegisterHandler(self):
        runner = P4PRunner()
        
        class DummyHandler(NetHandler):
            async def handle(self, data: bytes, addr: tuple[str, int]) -> None:
                pass
        
        handler = DummyHandler()
        flag = uuid4()
        assert runner.secureUserNet.registerHandler(flag, handler)

    def testSendToSecureUsesNetForSmallPacketAndFragmentNetForLargePacket(self):
        runner = P4PRunner()
        addr = ("127.0.0.1", 8080)

        class DummyEncrypter:
            def encrypt(self, data: bytes) -> tuple[int, bytes]:
                return 1, data

        runner.secureNet._encrypters[addr] = DummyEncrypter()
        netCalls = []
        fragmentCalls = []
        runner.net.sendTo = lambda data, destination: netCalls.append((data, destination)) or True
        runner.fragmentNet.sendTo = lambda data, destination: fragmentCalls.append((data, destination)) or True

        assert runner.secureNet.sendToSecure(b"small", addr) == runner.secureNet.SendToSecureResult.SUCCESS
        assert len(netCalls) == 1
        assert fragmentCalls == []

        largeData = b"x" * (SOCKET_BUFFER - len(runner.magic) + 1)
        assert runner.secureNet.sendToSecure(
            largeData,
            addr,
            allowFragmentation=True
        ) == runner.secureNet.SendToSecureResult.SUCCESS
        assert len(netCalls) == 1
        assert len(fragmentCalls) == 1

    def testSendToSecureDoesNotUseFragmentNetWhenDisabled(self):
        runner = P4PRunner()
        addr = ("127.0.0.1", 8080)

        class DummyEncrypter:
            def encrypt(self, data: bytes) -> tuple[int, bytes]:
                return 1, data

        runner.secureNet._encrypters[addr] = DummyEncrypter()
        netCalls = []
        fragmentCalls = []
        runner.net.sendTo = lambda data, destination: netCalls.append((data, destination)) or True
        runner.fragmentNet.sendTo = lambda data, destination: fragmentCalls.append((data, destination)) or True

        largeData = b"x" * (SOCKET_BUFFER - len(runner.magic) + 1)
        assert runner.secureNet.sendToSecure(
            largeData,
            addr,
            allowFragmentation=False
        ) == runner.secureNet.SendToSecureResult.SUCCESS
        assert len(netCalls) == 1
        assert fragmentCalls == []

class TestSecureNetCommunication:
    @pytest.mark.asyncio
    async def testSecureNetHello(self):
        runner = P4PRunner()
        secureNet = runner.secureNet
        await runner.begin()
        await asyncio.sleep(0.1)

        runner2 = P4PRunner()
        secureNet2 = runner2.secureNet
        await runner2.begin()
        await asyncio.sleep(0.1)

        assert await secureNet2.hello(
            NodeIdentify(
                ip="127.0.0.1",
                port=runner.net._protocolV4.transport.get_extra_info("sockname")[1],
                publicKey=runner.signer.publicKey
            )
        ) == runner2.secureNet.HelloResult.SUCCESS
        await asyncio.sleep(0.1)
        assert secureNet.confirmedAddrsToPublicKeys
        assert secureNet2.confirmedAddrsToPublicKeys
    @pytest.mark.asyncio
    async def testSecureUserNetCommunication(self):
        runner = P4PRunner()
        class TestNetHandler(NetHandler):
            def __init__(self):
                self.receivedData = []
                self.receivedAddr = []

            async def handle(self, data:bytes, addr:tuple[str, int]) -> None:
                self.receivedData.append(data)
                self.receivedAddr.append(addr)
        handler = TestNetHandler()
        assert runner.secureNet.registerHandler(handler)
        await runner.begin()

        runner2 = P4PRunner()
        secureNet2 = runner2.secureNet
        await runner2.begin()

        netNI = NodeIdentify(
            ip="127.0.0.1",
            port=runner.net._protocolV4.transport.get_extra_info("sockname")[1],
            publicKey=runner.signer.publicKey
        )
        assert await secureNet2.hello(netNI) == secureNet2.HelloResult.SUCCESS

        await asyncio.sleep(0.1)

        assert runner.secureNet.confirmedAddrsToPublicKeys
        assert secureNet2.confirmedAddrsToPublicKeys
        
        data = b"Hello, SecureNet!"
        assert secureNet2.sendToSecure(data, netNI) == secureNet2.SendToSecureResult.SUCCESS

        await asyncio.sleep(0.1)

        assert handler.receivedData
        assert handler.receivedAddr
