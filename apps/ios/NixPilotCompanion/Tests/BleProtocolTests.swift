import XCTest
@testable import NixPilot

final class BleProtocolTests: XCTestCase {
    func testSingleAndMultiChunkRoundTrip() {
        let payload = Data(String(repeating: "{\"v\":123,\"k\":0.0042}", count: 40).utf8)
        let chunks = BleChunkCodec.encode(payload: payload, msgId: 7, maxPayload: 175)
        XCTAssertGreaterThan(chunks.count, 3)

        var assembler = BleChunkAssembler()
        var result: Data?
        for (idx, chunk) in chunks.enumerated() {
            XCTAssertLessThanOrEqual(chunk.count, 178)
            XCTAssertEqual(chunk[0], 7)
            XCTAssertEqual(chunk[1], UInt8(idx))
            XCTAssertEqual(chunk[2], UInt8(chunks.count))
            let out = assembler.feed(chunk)
            if idx < chunks.count - 1 {
                XCTAssertNil(out)
            } else {
                result = out
            }
        }
        XCTAssertEqual(result, payload)
    }

    func testOutOfOrderReassemblyAndDropRecovery() {
        let payloadA = Data(repeating: 0x41, count: 400)
        let chunksA = BleChunkCodec.encode(payload: payloadA, msgId: 1, maxPayload: 175)
        let payloadB = Data("{\"ok\":true,\"speed\":65.2}".utf8)
        let chunksB = BleChunkCodec.encode(payload: payloadB, msgId: 2, maxPayload: 10)

        var assembler = BleChunkAssembler()
        // Drop chunk 1 of msg 1, then deliver msg 2 in reverse order
        XCTAssertNil(assembler.feed(chunksA[0]))
        var recovered: Data?
        for chunk in chunksB.reversed() {
            if let out = assembler.feed(chunk) {
                recovered = out
            }
        }
        XCTAssertEqual(recovered, payloadB)
    }

    func testDirectJsonPassthrough() {
        let raw = Data("{\"cmd\":\"clear\"}".utf8)
        var assembler = BleChunkAssembler()
        XCTAssertEqual(assembler.feed(raw), raw)
    }
}
