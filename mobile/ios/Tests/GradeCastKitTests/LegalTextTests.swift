import XCTest
@testable import GradeCastKit

/// Seen 15 Nov on the iPhone Duo: the Terms of Use showed "# GradeCast alpha" and "## What this is" as typed.
/// The served documents are Markdown; the app shows headings, list items and paragraphs, never the marks.
final class LegalTextTests: XCTestCase {
    func testHeadingsListsAndParagraphsAreReadFromTheMarkdown() {
        let text = """
        # GradeCast alpha: Terms of Use

        DRAFT. Written as a starting point.
        It is not in force.

        ## What this is

        - one
        * two
        A **bold** word.
        """
        XCTAssertEqual(LegalText.blocks(text), [
            .heading(level: 1, text: "GradeCast alpha: Terms of Use"),
            .paragraph("DRAFT. Written as a starting point. It is not in force."),
            .heading(level: 2, text: "What this is"),
            .item("one"), .item("two"),
            .paragraph("A **bold** word."),
        ])
    }

    func testPlainTextStaysOneParagraph() {
        XCTAssertEqual(LegalText.blocks("Just words."), [.paragraph("Just words.")])
        XCTAssertEqual(LegalText.blocks("  \n\n "), [])
    }
}
