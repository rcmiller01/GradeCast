import Foundation
import XCTest
@testable import GradeCastKit

/// The PriceCharting market value on the book page (15 Nov), as the web's MarketValueCard and MarketValueChart
/// show it, from the same routes (GET /api/collection/{id}/market-value, POST .../refresh).
private let sample: [String: Any] = [
    "source": "pricecharting",
    "match": ["state": "matched", "query": "X-Men 241", "candidates": [], "product_id": "pc-1",
              "product_name": "Uncanny X-Men #241", "product_image": "https://example.invalid/c.jpg",
              "matched_by": "owner", "searched_at": NSNull(), "has_front_photo": true, "something_new": 3],
    "value": ["source": "pricecharting", "product_id": "pc-1", "grade": "5.5", "low_grade": "5.0", "low": 100.5,
              "high_grade": "6.0", "high": 125.0, "average": 112.75, "floored": false, "exact": false,
              "one_side": false, "ungraded": NSNull(), "published_grades": ["2.0", "4.0", "5.0", "6.0", "8.0"],
              "fetched_at": "2026-11-14T15:30:00+00:00"],
    "no_price": NSNull(),
    "history": [["date": "2026-11-14", "average": 36.95], ["date": "2026-11-15", "average": 35.5],
                ["date": "2026-11-16", "average": 40.0]],
    "named": NSNull(),
]

private func decode(_ json: [String: Any]) throws -> MarketValueAnswer {
    try JSONDecoder().decode(MarketValueAnswer.self, from: JSONSerialization.data(withJSONObject: json))
}

private func priced(grade: String, low: (String, Double), high: (String, Double), average: Double,
                   floored: Bool = false, exact: Bool = false, oneSide: Bool = false) throws -> MarketValueAnswer.Value {
    var json = sample
    json["value"] = ["grade": grade, "low_grade": low.0, "low": low.1, "high_grade": high.0, "high": high.1,
                     "average": average, "floored": floored, "exact": exact, "one_side": oneSide,
                     "published_grades": ["2.0", "4.0"], "fetched_at": "2026-11-14T15:30:00Z"]
    return try XCTUnwrap(try decode(json).value)
}

private let utc = TimeZone(identifier: "UTC")!

final class MarketValueDecodingTests: XCTestCase {
    func testTheSampleDecodesAndUnknownKeysAreIgnored() throws {
        let answer = try decode(sample)
        XCTAssertEqual(answer.match.state, "matched")
        XCTAssertTrue(answer.match.isMatched)
        XCTAssertEqual(answer.match.productName, "Uncanny X-Men #241")
        XCTAssertEqual(answer.match.productImage?.absoluteString, "https://example.invalid/c.jpg")
        XCTAssertEqual(answer.match.matchedBy, "owner")
        let value = try XCTUnwrap(answer.value)
        XCTAssertEqual(value.grade, "5.5")
        XCTAssertEqual(value.lowGrade, "5.0")
        XCTAssertEqual(value.low, 100.5)
        XCTAssertEqual(value.highGrade, "6.0")
        XCTAssertEqual(value.high, 125)
        XCTAssertEqual(value.average, 112.75)
        XCTAssertFalse(value.floored || value.exact || value.oneSide)
        XCTAssertEqual(value.publishedGrades, ["2.0", "4.0", "5.0", "6.0", "8.0"])
        XCTAssertEqual(value.fetchedAt, "2026-11-14T15:30:00+00:00")
        XCTAssertNil(answer.noPrice)
        XCTAssertEqual(answer.history, [MarketPoint(date: "2026-11-14", average: 36.95),
                                        MarketPoint(date: "2026-11-15", average: 35.5),
                                        MarketPoint(date: "2026-11-16", average: 40)])
    }

    func testAMissingHistoryIsEmptyAndAnUnmatchedComicHasNoValue() throws {
        let answer = try decode(["source": "pricecharting",
                                 "match": ["state": "candidates", "product_id": NSNull(), "product_name": NSNull(),
                                           "product_image": NSNull(), "matched_by": NSNull()],
                                 "value": NSNull()])
        XCTAssertEqual(answer.history, [])
        XCTAssertNil(answer.value)
        XCTAssertNil(answer.noPrice)
        XCTAssertFalse(answer.match.isMatched)
        XCTAssertNil(answer.match.productName)
    }

    func testNoPriceDecodes() throws {
        var json = sample
        json["value"] = NSNull()
        json["no_price"] = ["grade": "0.5", "nearest_grade": "2.0"]
        let answer = try decode(json)
        XCTAssertEqual(answer.noPrice, MarketValueAnswer.NoPrice(grade: "0.5", nearestGrade: "2.0"))
    }
}

final class MarketValueWordsTests: XCTestCase {
    func testMoneyIsUSDollars() {
        XCTAssertEqual(MarketValueWords.money(100.5), "$100.50")
        XCTAssertEqual(MarketValueWords.money(1234), "$1,234.00")
    }

    func testBelowAboveAndTheAverage() throws {
        let value = try XCTUnwrap(try decode(sample).value)
        XCTAssertEqual(MarketValueWords.lines(value), [
            .init(label: "At 5.0 (below)", amount: "$100.50"),
            .init(label: "At 6.0 (above)", amount: "$125.00"),
            .init(label: "Average, your value", amount: "$112.75", isValue: true),
        ])
        XCTAssertEqual(MarketValueWords.notes(value), [
            "PriceCharting publishes prices at 2.0, 4.0, 5.0, 6.0, 8.0 for this comic. Their 4.0, 6.0 and 8.0 prices also "
                + "cover 4.5, 6.5 and 8.5. Your locked grade is 5.5; the value is the average of the published grade below and above it.",
        ])
    }

    func testAnExactGradeIsOneLineAndYourValue() throws {
        let exact = try priced(grade: "6.0", low: ("6.0", 125), high: ("6.0", 125), average: 125, exact: true)
        XCTAssertEqual(MarketValueWords.lines(exact), [
            .init(label: "At 6.0", amount: "$125.00"),
            .init(label: "Your value", amount: "$125.00", isValue: true),
        ])
    }

    func testAFlooredGradeSaysThePriceIsSetAtTheLowest() throws {
        let floored = try priced(grade: "1.5", low: ("2.0", 20), high: ("2.0", 20), average: 20, floored: true)
        XCTAssertEqual(MarketValueWords.lines(floored), [
            .init(label: "At 2.0", amount: "$20.00"),
            .init(label: "Your value", amount: "$20.00", isValue: true),
        ])
        XCTAssertEqual(MarketValueWords.notes(floored).first,
                       "Your grade is 1.5. PriceCharting's lowest graded price is at 2.0, so the price is set at 2.0.")
    }

    func testOneSideSaysOnlyThatPriceIsUsed() throws {
        let one = try priced(grade: "5.5", low: ("5.0", 100), high: ("5.0", 100), average: 100, oneSide: true)
        XCTAssertEqual(MarketValueWords.lines(one).last, .init(label: "Your value", amount: "$100.00", isValue: true))
        XCTAssertEqual(MarketValueWords.notes(one).first,
                       "PriceCharting has no price within 1 point on the other side of your 5.5, so only the 5.0 price is used.")
    }

    func testNoPriceAndNoValueYet() throws {
        var json = sample
        json["value"] = NSNull()
        json["no_price"] = ["grade": "0.5", "nearest_grade": "2.0"]
        XCTAssertEqual(MarketValueWords.withoutValue(try decode(json)),
                       "No price listed: PriceCharting's nearest graded price is at 2.0, more than 1 point from your 0.5.")
        json["no_price"] = NSNull()
        XCTAssertEqual(MarketValueWords.withoutValue(try decode(json)),
                       "No value yet: this comic has no locked grade, or PriceCharting has no graded prices for it.")
        XCTAssertNil(MarketValueWords.withoutValue(try decode(sample)))
    }

    func testMatchedToWithTheDayOfThePrices() throws {
        let answer = try decode(sample)
        XCTAssertEqual(MarketValueWords.matched(answer, timeZone: utc), "Matched to Uncanny X-Men #241 · prices from Nov 14, 2026")
        var auto = sample
        auto["match"] = ["state": "matched", "product_name": "Uncanny X-Men #241", "matched_by": "auto"]
        auto["value"] = NSNull()
        XCTAssertEqual(MarketValueWords.matched(try decode(auto), timeZone: utc), "Matched to Uncanny X-Men #241 (the only exact match)")
    }

    func testTheFetchDayIsTheInstantInTheReadersTimeZone() {
        let newYork = TimeZone(identifier: "America/New_York")!
        XCTAssertEqual(MarketValueWords.fetchedOn("2026-11-15T03:00:00Z", timeZone: utc), "Nov 15, 2026")
        XCTAssertEqual(MarketValueWords.fetchedOn("2026-11-15T03:00:00Z", timeZone: newYork), "Nov 14, 2026")
        XCTAssertEqual(MarketValueWords.fetchedOn("2026-11-15T03:00:00.123456+00:00", timeZone: utc), "Nov 15, 2026")
        XCTAssertNil(MarketValueWords.fetchedOn("not a date", timeZone: utc))
    }

    func testAnUnmatchedComicIsPickedOnTheWeb() {
        XCTAssertEqual(MarketValueWords.pickOnWeb, "Pick which PriceCharting comic this is on the web.")
        XCTAssertEqual(MarketValueWords.saidNone, "You said none of PriceCharting's comics is this one.")
    }
}

final class MarketChartTests: XCTestCase {
    private func points(_ values: [(String, Double)]) -> [MarketPoint] { values.map { MarketPoint(date: $0.0, average: $0.1) } }

    func testNoHistoryIsNothingAndOneDayWaitsForTheSecond() {
        XCTAssertEqual(MarketChart.state([]), .nothing)
        XCTAssertEqual(MarketChart.state(points([("2026-11-14", 36.95)])),
                       .waiting("The chart starts with a second day of prices. Prices are read every morning."))
    }

    func testTheLineIsDescribedInWords() throws {
        guard case .chart(let chart) = MarketChart.state(try decode(sample).history) else { return XCTFail("no chart") }
        XCTAssertEqual(chart.description, "Your value from Nov 14, 2026 ($36.95) to Nov 16, 2026 ($40.00)")
        XCTAssertEqual(chart.change, "Up $3.05 since Nov 14, 2026")
        XCTAssertEqual(chart.high, "High $40.00")
        XCTAssertEqual(chart.low, "Low $35.50")
        XCTAssertEqual(chart.points.count, 3)
        XCTAssertEqual(chart.points.first?.x ?? -1, 0, accuracy: 0.0001)
        XCTAssertEqual(chart.points.last?.x ?? -1, 1, accuracy: 0.0001)
        XCTAssertEqual(chart.points[2].y, 0, accuracy: 0.0001)   // the high at the top
        XCTAssertEqual(chart.points[1].y, 1, accuracy: 0.0001)   // the low at the bottom
    }

    func testDownAndNoChange() {
        guard case .chart(let down) = MarketChart.state(points([("2026-11-14", 40), ("2026-11-15", 36.95)])) else { return XCTFail() }
        XCTAssertEqual(down.change, "Down $3.05 since Nov 14, 2026")
        guard case .chart(let flat) = MarketChart.state(points([("2026-11-14", 40), ("2026-11-15", 40)])) else { return XCTFail() }
        XCTAssertEqual(flat.change, "No change since Nov 14, 2026")
        XCTAssertEqual(flat.points.map(\.y), [0.5, 0.5])          // a flat line sits in the middle
    }

    /// A calendar day stays that day whatever the phone's time zone (never read as UTC midnight and shifted).
    func testADayIsACalendarDayInAnyTimeZone() {
        for zone in ["America/Los_Angeles", "Pacific/Honolulu", "Asia/Tokyo", "UTC"] {
            XCTAssertEqual(MarketValueWords.day("2026-11-14", timeZone: TimeZone(identifier: zone)!), "Nov 14, 2026", zone)
        }
        XCTAssertEqual(MarketValueWords.day("2026-01-01"), "Jan 1, 2026")
        XCTAssertNil(MarketValueWords.day("14/11/2026"))
    }
}

final class MarketValueAPITests: XCTestCase {
    private func api(_ http: FakeHTTP) -> CaptureAPI { CaptureAPI(base: apiBase, http: http, bearer: { "tok" }) }
    private let path = "/api/collection/item-1/market-value"

    func testReadsTheValueWithTheBearer() async throws {
        let http = FakeHTTP()
        http.answer("GET", path, json: sample)
        let answer = try await api(http).marketValue("item-1")
        XCTAssertEqual(answer?.value?.average, 112.75)
        XCTAssertEqual(http.last(path)?.headers["Authorization"], "Bearer tok")
        XCTAssertEqual(http.last(path)?.method, "GET")
    }

    /// 404: this account may not see values (or the comic is gone). Nothing is shown, so no answer.
    func testNotFoundIsNoAnswer() async throws {
        let http = FakeHTTP()
        http.answer("GET", path, status: 404, json: ["detail": "Not Found"])
        let answer = try await api(http).marketValue("item-1")
        XCTAssertNil(answer)
    }

    func testRefreshPostsAnEmptyBodyAndGivesTheNewAnswer() async throws {
        let http = FakeHTTP()
        http.answer("POST", path + "/refresh", json: sample)
        let answer = try await api(http).refreshMarketValue("item-1")
        XCTAssertEqual(answer.match.productName, "Uncanny X-Men #241")
        let sent = try XCTUnwrap(http.last(path + "/refresh"))
        XCTAssertEqual(sent.method, "POST")
        XCTAssertEqual(sent.body?.count, 0)
        XCTAssertEqual(sent.headers["Authorization"], "Bearer tok")
        XCTAssertEqual(sent.headers["Content-Type"], "application/json")
    }

    func testRefreshShowsTheServersWords() async {
        for (status, detail) in [(409, "Pick the PriceCharting comic first."),
                                 (502, "PriceCharting could not be reached. Try again in a minute.")] {
            let http = FakeHTTP()
            http.answer("POST", path + "/refresh", status: status, json: ["detail": detail])
            do { _ = try await api(http).refreshMarketValue("item-1"); XCTFail("no refusal for \(status)") }
            catch let refusal as APIRefusal { XCTAssertEqual(refusal, APIRefusal(status: status, message: detail)) }
            catch { XCTFail("\(error)") }
        }
    }

    func testNoConnectionIsSaid() async {
        let http = FakeHTTP()
        http.offline = true
        do { _ = try await api(http).refreshMarketValue("item-1"); XCTFail("no refusal") }
        catch let refusal as APIRefusal {
            XCTAssertEqual(refusal, APIRefusal(status: nil, message: "PriceCharting could not be reached. Check your connection."))
        } catch { XCTFail("\(error)") }
        do { _ = try await api(http).marketValue("item-1"); XCTFail("no refusal") }
        catch let refusal as APIRefusal { XCTAssertEqual(refusal.message, MarketValueWords.unreachable) }
        catch { XCTFail("\(error)") }
    }
}

/// 15 Nov: with a price on one side only, the node sends that grade as both low and high; it is listed once.
final class MarketValueOneSideTests: XCTestCase {
    func testAPriceOnOneSideIsListedOnce() throws {
        let value = try priced(grade: "6.5", low: ("6.0", 20.72), high: ("6.0", 20.72), average: 20.72, oneSide: true)
        let lines = MarketValueWords.lines(value)
        XCTAssertEqual(lines.map(\.label), ["At 6.0", "Your value"])
        XCTAssertEqual(lines.map(\.amount), ["$20.72", "$20.72"])
    }
}
