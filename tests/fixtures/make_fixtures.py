"""Regenerate the deterministic tiny PDF fixtures committed with the test suite."""

from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen.canvas import Canvas

FIXTURES = Path(__file__).resolve().parent

PAPERS = {
    "category-theory.pdf": (
        "Universal Properties in Category Theory",
        "Ada Category",
        [
            "The Yoneda lemma identifies natural transformations from a representable "
            "functor with elements of the target functor. The universal property controls "
            "the construction and makes the correspondence canonical.",
            "Theorem 4.2 and its proof use the universal property to establish uniqueness. "
            "Naturality then follows by composing the unique mediating morphisms.",
        ],
    ),
    "topology.pdf": (
        "Compactness and Open Covers",
        "Emmy Topology",
        [
            "A topological space is compact when every open cover has a finite subcover. "
            "The finite intersection property is an equivalent characterization.",
            "Sequential compactness and compactness agree in metric spaces. The proof uses "
            "nested balls and a diagonal subsequence argument.",
        ],
    ),
    "computability.pdf": (
        "Diagonal Arguments in Computability",
        "Alan Recursion",
        [
            "Diagonalization constructs an object that differs from the nth listed object "
            "at position n. This proves that no enumeration can contain every target.",
            "The halting problem is undecidable: assuming a decider, self-reference creates "
            "a program whose behavior contradicts the decider's prediction.",
        ],
    ),
}


def make_pdf(path: Path, title: str, author: str, pages: list[str]) -> None:
    canvas = Canvas(str(path), pagesize=letter, invariant=1)
    canvas.setTitle(title)
    canvas.setAuthor(author)
    for page_number, text in enumerate(pages, start=1):
        canvas.setFont("Helvetica-Bold", 14)
        canvas.drawString(72, 740, title)
        canvas.setFont("Helvetica", 10)
        canvas.drawString(72, 720, f"Page {page_number}")
        text_object = canvas.beginText(72, 680)
        text_object.setFont("Helvetica", 11)
        words = text.split()
        line: list[str] = []
        for word in words:
            if len(" ".join([*line, word])) > 82:
                text_object.textLine(" ".join(line))
                line = [word]
            else:
                line.append(word)
        if line:
            text_object.textLine(" ".join(line))
        canvas.drawText(text_object)
        canvas.showPage()
    canvas.save()


def main() -> None:
    for filename, (title, author, pages) in PAPERS.items():
        make_pdf(FIXTURES / filename, title, author, pages)


if __name__ == "__main__":
    main()
