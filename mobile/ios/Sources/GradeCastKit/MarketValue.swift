import Foundation

/// A comic's market value from PriceCharting (GET /api/collection/{item_id}/market-value), shown on the book page
/// as the web's MarketValueCard shows it (impressable-pwa/src/components/MarketValueCard.tsx). Robert, 15 Nov:
/// "now do pricecharting on the phone apps". The phone shows the value, the matched comic, the chart and
/// "Get today's prices"; picking which PriceCharting comic is the owner's stays on the web.
/// Unknown keys are ignored; only what the phone shows is read.
public struct MarketValueAnswer: Decodable, Sendable, Equatable {
    public struct Match: Decodable, Sendable, Equatable {
        /// unmatched, candidates, matched or no_match.
        public let state: String
        public let productID: String?
        public let productName: String?
        public let productImage: URL?
        /// owner or auto.
        public let matchedBy: String?
        public var isMatched: Bool { state == "matched" }

        enum CodingKeys: String, CodingKey {
            case state, productID = "product_id", productName = "product_name", productImage = "product_image",
                 matchedBy = "matched_by"
        }
        public init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            state = try c.decodeIfPresent(String.self, forKey: .state) ?? "unmatched"
            productID = try c.decodeIfPresent(String.self, forKey: .productID)
            productName = try c.decodeIfPresent(String.self, forKey: .productName)
            productImage = (try? c.decodeIfPresent(String.self, forKey: .productImage)).flatMap { $0 }.flatMap(URL.init(string:))
            matchedBy = try c.decodeIfPresent(String.self, forKey: .matchedBy)
        }
    }

    public struct Value: Decodable, Sendable, Equatable {
        public let grade: String
        public let lowGrade: String
        public let low: Double
        public let highGrade: String
        public let high: Double
        public let average: Double
        public let floored: Bool
        public let exact: Bool
        /// Only one side was within 1 point of the locked grade; its price alone is the value.
        public let oneSide: Bool
        public let publishedGrades: [String]
        public let fetchedAt: String?

        enum CodingKeys: String, CodingKey {
            case grade, lowGrade = "low_grade", low, highGrade = "high_grade", high, average, floored, exact,
                 oneSide = "one_side", publishedGrades = "published_grades", fetchedAt = "fetched_at"
        }
        public init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            grade = try c.decode(String.self, forKey: .grade)
            lowGrade = try c.decode(String.self, forKey: .lowGrade)
            low = try c.decode(Double.self, forKey: .low)
            highGrade = try c.decodeIfPresent(String.self, forKey: .highGrade) ?? lowGrade
            high = try c.decodeIfPresent(Double.self, forKey: .high) ?? low
            average = try c.decode(Double.self, forKey: .average)
            floored = try c.decodeIfPresent(Bool.self, forKey: .floored) ?? false
            exact = try c.decodeIfPresent(Bool.self, forKey: .exact) ?? false
            oneSide = try c.decodeIfPresent(Bool.self, forKey: .oneSide) ?? false
            publishedGrades = try c.decodeIfPresent([String].self, forKey: .publishedGrades) ?? []
            fetchedAt = try c.decodeIfPresent(String.self, forKey: .fetchedAt)
        }
    }

    /// A matched comic with no price: no published grade within 1 point of its locked grade.
    public struct NoPrice: Decodable, Sendable, Equatable {
        public let grade: String
        public let nearestGrade: String
        public init(grade: String, nearestGrade: String) { self.grade = grade; self.nearestGrade = nearestGrade }
        enum CodingKeys: String, CodingKey { case grade, nearestGrade = "nearest_grade" }
    }

    public let match: Match
    public let value: Value?
    public let noPrice: NoPrice?
    /// One point a day, oldest first; empty until the comic is matched.
    public let history: [MarketPoint]

    enum CodingKeys: String, CodingKey { case match, value, noPrice = "no_price", history }
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        match = try c.decode(Match.self, forKey: .match)
        value = try c.decodeIfPresent(Value.self, forKey: .value)
        noPrice = try c.decodeIfPresent(NoPrice.self, forKey: .noPrice)
        history = try c.decodeIfPresent([MarketPoint].self, forKey: .history) ?? []
    }
}

/// One day of the comic's value: the day's last reading at the locked grade. `date` is a calendar day, YYYY-MM-DD.
public struct MarketPoint: Decodable, Sendable, Equatable {
    public let date: String
    public let average: Double
    public init(date: String, average: Double) { self.date = date; self.average = average }
}

/// The card's words, as on the web.
public enum MarketValueWords {
    public static let pickOnWeb = "Pick which PriceCharting comic this is on the web."
    public static let saidNone = "You said none of PriceCharting's comics is this one."
    public static let unreachable = "PriceCharting could not be reached. Check your connection."
    public static let refresh = "Get today's prices"

    public struct Line: Equatable, Sendable {
        public let label: String
        public let amount: String
        /// The comic's value (the last line, set apart).
        public let isValue: Bool
        public init(label: String, amount: String, isValue: Bool = false) {
            self.label = label; self.amount = amount; self.isValue = isValue
        }
    }

    public static func money(_ value: Double) -> String {
        let format = NumberFormatter()
        format.locale = Locale(identifier: "en_US")
        format.numberStyle = .currency
        format.currencyCode = "USD"
        return format.string(from: NSNumber(value: value)) ?? String(format: "$%.2f", value)
    }

    /// The price lines: below, above (or the one grade), then the value.
    public static func lines(_ value: MarketValueAnswer.Value) -> [Line] {
        var lines: [Line] = []
        // A price on one side only comes with the same grade low and high: listed once (15 Nov).
        if value.exact || value.lowGrade == value.highGrade {
            lines.append(Line(label: "At \(value.lowGrade)", amount: money(value.low)))
        } else {
            lines.append(Line(label: "At \(value.lowGrade)\(value.floored ? "" : " (below)")", amount: money(value.low)))
            if !value.floored { lines.append(Line(label: "At \(value.highGrade) (above)", amount: money(value.high))) }
        }
        lines.append(Line(label: value.lowGrade == value.highGrade ? "Your value" : "Average, your value",
                          amount: money(value.average), isValue: true))
        return lines
    }

    /// The notes under the lines: floored, one side, and PriceCharting's published grades.
    public static func notes(_ value: MarketValueAnswer.Value) -> [String] {
        var notes: [String] = []
        if value.floored {
            notes.append("Your grade is \(value.grade). PriceCharting's lowest graded price is at \(value.lowGrade), so the price is set at \(value.lowGrade).")
        }
        if value.oneSide {
            notes.append("PriceCharting has no price within 1 point on the other side of your \(value.grade), so only the \(value.lowGrade) price is used.")
        }
        notes.append("PriceCharting publishes prices at \(value.publishedGrades.joined(separator: ", ")) for this comic. Their 4.0, 6.0 and 8.0 prices also "
                     + "cover 4.5, 6.5 and 8.5. Your locked grade is \(value.grade); the value is the average of the published grade below and above it.")
        return notes
    }

    /// For a matched comic without a value: why. Nil when there is a value.
    public static func withoutValue(_ answer: MarketValueAnswer) -> String? {
        guard answer.value == nil else { return nil }
        if let none = answer.noPrice {
            return "No price listed: PriceCharting's nearest graded price is at \(none.nearestGrade), more than 1 point from your \(none.grade)."
        }
        return "No value yet: this comic has no locked grade, or PriceCharting has no graded prices for it."
    }

    /// "Matched to <name>", how, and the day of the prices.
    public static func matched(_ answer: MarketValueAnswer, timeZone: TimeZone = .current) -> String {
        var text = "Matched to \(answer.match.productName ?? "")"
        if answer.match.matchedBy == "auto" { text += " (the only exact match)" }
        if let fetched = answer.value?.fetchedAt, let day = fetchedOn(fetched, timeZone: timeZone) {
            text += " · prices from \(day)"
        }
        return text
    }

    /// The day an instant falls on where the reader is (the web's `new Date(iso)`).
    public static func fetchedOn(_ iso: String, timeZone: TimeZone = .current) -> String? {
        guard let instant = instant(iso) else { return nil }
        return dayFormatter(timeZone).string(from: instant)
    }

    /// A calendar day ("2026-11-14") in words, never shifted by the time zone.
    public static func day(_ date: String, timeZone: TimeZone = .current) -> String? {
        let parts = date.split(separator: "-").map { Int($0) }
        guard parts.count == 3, let year = parts[0], let month = parts[1], let day = parts[2],
              (1...12).contains(month), (1...31).contains(day) else { return nil }
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = timeZone
        guard let noon = calendar.date(from: DateComponents(year: year, month: month, day: day, hour: 12)) else { return nil }
        return dayFormatter(timeZone).string(from: noon)
    }

    private static func dayFormatter(_ timeZone: TimeZone) -> DateFormatter {
        let format = DateFormatter()
        format.locale = Locale(identifier: "en_US_POSIX")
        format.calendar = Calendar(identifier: .gregorian)
        format.timeZone = timeZone
        format.dateFormat = "MMM d, yyyy"
        return format
    }

    /// ISO 8601 with or without fractional seconds (Python writes six digits); no offset is read as UTC.
    private static func instant(_ iso: String) -> Date? {
        var text = iso.trimmingCharacters(in: .whitespaces)
        if let dot = text.firstIndex(of: ".") {
            let digits = text[text.index(after: dot)...].prefix { $0.isNumber }
            text.removeSubrange(dot..<text.index(dot, offsetBy: digits.count + 1))
        }
        let parse = ISO8601DateFormatter()
        parse.formatOptions = [.withInternetDateTime]
        return parse.date(from: text) ?? parse.date(from: text + "Z")
    }
}

/// The comic's value over time (the web's MarketValueChart): drawn from the second day on, and said in words too.
public struct MarketChart: Equatable, Sendable {
    public enum State: Equatable, Sendable {
        case nothing
        case waiting(String)
        case chart(MarketChart)
    }

    /// A point on the line, both in 0...1: x left to right, y from the top (the high) to the bottom (the low).
    public struct Point: Equatable, Sendable {
        public let x: Double
        public let y: Double
        public let date: String
        public let average: Double
    }

    public let points: [Point]
    /// The accessibility label: first and latest day and value.
    public let description: String
    public let change: String
    public let high: String
    public let low: String

    public static func state(_ history: [MarketPoint], timeZone: TimeZone = .current) -> State {
        if history.isEmpty { return .nothing }
        if history.count == 1 { return .waiting("The chart starts with a second day of prices. Prices are read every morning.") }
        return .chart(MarketChart(history, timeZone: timeZone))
    }

    private init(_ history: [MarketPoint], timeZone: TimeZone) {
        let money = MarketValueWords.money
        let dayOf = { (date: String) in MarketValueWords.day(date, timeZone: timeZone) ?? date }
        let first = history[0], last = history[history.count - 1]
        let values = history.map(\.average)
        let highest = values.max()!, lowest = values.min()!
        let span = highest - lowest
        points = history.enumerated().map { index, point in
            Point(x: Double(index) / Double(history.count - 1),
                  y: span == 0 ? 0.5 : (highest - point.average) / span,
                  date: point.date, average: point.average)
        }
        let since = dayOf(first.date)
        let delta = ((last.average - first.average) * 100).rounded() / 100
        description = "Your value from \(since) (\(money(first.average))) to \(dayOf(last.date)) (\(money(last.average)))"
        change = delta > 0 ? "Up \(money(delta)) since \(since)"
            : delta < 0 ? "Down \(money(-delta)) since \(since)" : "No change since \(since)"
        high = "High \(money(highest))"
        low = "Low \(money(lowest))"
    }
}

extension CaptureAPI {
    /// The comic's PriceCharting match and value, or nil when this account may not see values (404) or the comic
    /// is not found: then the book page shows nothing of it. `itemID` is the node's collection item id.
    public func marketValue(_ itemID: String) async throws -> MarketValueAnswer? {
        let request = try Wire.request(base, "api/collection/\(itemID)/market-value", bearer: try await bearer())
        return try await marketCall(request, missingIsNil: true)
    }

    /// Reads today's prices from PriceCharting. A refusal carries the server's words (409: pick the comic first;
    /// 502: PriceCharting could not be reached).
    public func refreshMarketValue(_ itemID: String) async throws -> MarketValueAnswer {
        let request = try Wire.request(base, "api/collection/\(itemID)/market-value/refresh", method: "POST",
                                       bearer: try await bearer(), json: [:])
        guard let answer = try await marketCall(request, missingIsNil: false) else {
            throw APIRefusal(status: 404, message: "Something went wrong. Try again.")
        }
        return answer
    }

    private func marketCall(_ request: URLRequest, missingIsNil: Bool) async throws -> MarketValueAnswer? {
        let fallback = "Something went wrong. Try again."
        let data: Data, response: HTTPURLResponse
        do { (data, response) = try await http.send(request) }
        catch is CancellationError { throw CancellationError() }
        catch { throw APIRefusal(status: nil, message: MarketValueWords.unreachable) }
        if missingIsNil && response.statusCode == 404 { return nil }
        guard (200..<300).contains(response.statusCode) else {
            throw APIRefusal(status: response.statusCode, message: Wire.serverWords(data) ?? fallback)
        }
        return try Wire.decode(MarketValueAnswer.self, data, fallback: fallback)
    }
}
