"""2. Search by meaning: ask a question in plain words and land on the passage."""

NUMBER = 2
SLUG = "search-by-meaning"
TITLE = "Search by meaning"

QUESTION = "cheapest way to customise a huge language model?"


def script(v):
    v.card(TITLE, "Ask a question in plain words, and land on the passage that answers it",
           "The search bar finds passages by what they mean, not just by the words in them. Let's try it.")

    v.use("alex")
    v.say("Type a question in plain words, the way you'd ask a colleague.", "Ask in plain words")
    v.goto("/")
    v.type("#q", QUESTION, enter=True)

    v.say("The LoRA paper comes out on top, although it never says cheap, or customise. "
          "That's search by meaning.", "Found by meaning, not by keywords")
    v.cue(0.15).spot(".result >> nth=0")

    v.say("Each hit shows its section and page. Yellow marks the words you typed; "
          "blue, the sentences closest in meaning.", "Section, page, and why it matched")
    v.spot(None)
    v.zoom(".result >> nth=0 >> .snippet >> nth=0", 1.8)

    v.say("Tap a hit to jump straight to that passage in the PDF.", "Jump to the passage")
    v.zoom(None)
    v.tap(".result >> nth=0 >> .snippet >> nth=0", settle=0.2)
    v.wait_for(".hl-layer .hl-sem")
    v.cue(0.6).zoom(".hl-layer .hl-sem >> nth=0", 2.0)

    v.say("Looking for an exact phrase? Put it in quotes, and only exact matches count.",
          "“Quotes” for an exact phrase")
    v.zoom(None)
    v.goto("/")
    v.type("#q", "\"internal covariate shift\"", enter=True)
    v.spot(".result >> nth=0 >> .snippet >> nth=0")

    v.say("Your own notes and highlights are searched as well.", "Your notes are searched too")
    v.goto("/")
    v.type("#q", "optimisation problem, not overfitting", enter=True)
    v.spot(".result >> nth=0 >> .counts")

    v.say("In a shared project, search covers the project's papers, and everyone's notes.",
          "In a project: the team's papers")
    v.goto("/")
    v.choose("#library-switch", "RAG assistant", settle=0.2)
    v.type("#q", "does the model miss facts in the middle of a long prompt?", enter=True)
    v.spot(".result >> nth=0")

    v.say("So: ask in plain words, or use quotes for an exact phrase. Then tap through to check the source.",
          "Plain questions, or “exact phrases”")
    v.spot(None)
