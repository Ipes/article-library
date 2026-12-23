"""1. My library and shared projects: what's private, what's shared, and how articles get from one to the other."""

NUMBER = 1
SLUG = "library-and-projects"
TITLE = "My library and shared projects"


def script(v):
    v.card(TITLE, "What's private, what's shared, and how papers move between them",
           "The Article Library has two kinds of libraries: your own, and shared projects. "
           "Here's the difference.")

    v.use("alex")
    v.say("This is My library: your personal collection of papers. Nobody else can see it.",
          "My library is private")
    v.goto("/")
    v.cue(0.3).spot("#library-switch")

    v.say("Papers are filed in folders. An article can be in several folders at once, like labels.",
          "Folders work like labels")
    v.tap("#folder-toggle")
    v.cue(0.75).tap(".folder-item .folder-name:has-text('Foundations')")

    v.say("Open a paper to read it. Your highlights are green, and you can keep notes on every article.",
          "Read, highlight, keep notes")
    v.tap(".article-row .row-link:has-text('Deep Residual Learning')", settle=0.3)
    v.wait_for(".hl-layer .hl")
    v.cue(0.45).zoom(".hl-layer .hl >> nth=0", 2.2)

    v.say("Now, to work on papers together, you use a shared project. Switch to it with the menu at the top.",
          "Projects are shared libraries")
    v.zoom(None)
    v.goto("/")
    v.cue(0.6).choose("#library-switch", "RAG assistant", settle=0.8)

    v.say("Everyone in a project sees the same papers, and each other's highlights and notes.",
          "Everyone sees the same papers")
    v.cue(0.2).spot(".article-list")

    v.say("Here, Maya highlighted a passage. Each person gets their own colour, with their name on it.",
          "Each person has a colour")
    v.tap(".article-row .row-link:has-text('Lost in the Middle')", settle=0.3)
    v.wait_for(".hl-layer .hl")
    v.zoom(".hl-layer .hl >> nth=0", 2.2)
    v.cue(0.55).tap(".hl-layer .hl >> nth=0", force=True, settle=0.1)
    v.zoom(None)
    v.spot("#pop-who")

    v.say("You can read Maya's notes, but only she can change them. Your own notes box is yours.",
          "Read everyone's notes; edit your own")
    v.tap("#pop-cancel", settle=0.2)
    v.zoom(None)
    v.tap("#panel-toggle", settle=0.3)
    v.tap("[data-tab=notes]", settle=0.3)
    v.spot("#member-notes")

    v.say("So how do papers get into a project? You copy them in from your own library.",
          "Copy papers in")
    v.goto("/")
    v.cue(0.5).tap(".article-row:has-text('LoRA') .row-check")
    v.tap("#copy-selected")

    v.say("Pick the project. Your highlights and notes stay private, unless you tick this box.",
          "Your notes stay private unless you tick the box")
    v.cue(0.6).spot("#copy-dialog label.check")
    v.tap("#copy-dialog label.check")

    v.say("The copy is independent: changing it in the project never touches your own library.",
          "Copies are independent")
    v.tap("#copy-go", settle=1.0)

    v.say("New projects and members are under Members and settings, in the same menu.",
          "Members and settings")
    v.choose("#library-switch", "RAG assistant", settle=0.4)
    v.choose("#library-switch", "Members and settings…", settle=1.0)

    v.say("That's it: My library is just for you; projects are for the team.",
          "My library: you. Projects: the team.")
