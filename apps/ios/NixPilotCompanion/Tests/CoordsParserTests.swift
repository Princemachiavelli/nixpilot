import XCTest
@testable import NixPilot

final class CoordsParserTests: XCTestCase {
    func testAppleMapsURL() {
        let parsed = CoordsParser.parse("https://maps.apple.com/?q=Trader+Joe%27s&ll=33.7901,-118.1234")
        XCTAssertNotNil(parsed)
        XCTAssertEqual(parsed!.latitude, 33.7901, accuracy: 1e-6)
        XCTAssertEqual(parsed!.longitude, -118.1234, accuracy: 1e-6)
        XCTAssertEqual(parsed?.placeName, "Trader Joe's")
    }

    func testGoogleMapsAtURL() {
        let parsed = CoordsParser.parse("https://www.google.com/maps/place/Mammoth+Lakes/@37.6485,-118.9721,14z")
        XCTAssertNotNil(parsed)
        XCTAssertEqual(parsed!.latitude, 37.6485, accuracy: 1e-6)
        XCTAssertEqual(parsed!.longitude, -118.9721, accuracy: 1e-6)
    }

    func testGoogleMapsBangCoords() {
        let parsed = CoordsParser.parse("https://www.google.com/maps/place/Test/@34.0,-118.0,15z/data=!3m1!4b1!4m5!3d34.0522!4d-118.2437")
        XCTAssertNotNil(parsed)
        XCTAssertEqual(parsed!.latitude, 34.0522, accuracy: 1e-6)
        XCTAssertEqual(parsed!.longitude, -118.2437, accuracy: 1e-6)
    }

    func testRawCoordinatePair() {
        let parsed = CoordsParser.parse("33.6846, -117.8265")
        XCTAssertNotNil(parsed)
        XCTAssertEqual(parsed!.latitude, 33.6846, accuracy: 1e-6)
        XCTAssertEqual(parsed!.longitude, -117.8265, accuracy: 1e-6)
        XCTAssertNil(parsed?.placeName)
    }

    func testOutOfRangeRejected() {
        XCTAssertNil(CoordsParser.parse("95.1234, -118.1234"))
        XCTAssertNil(CoordsParser.parse("not a coordinate"))
    }
}
