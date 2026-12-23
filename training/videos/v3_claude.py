"""3. Claude and your library: connect once, ask questions with cited answers, let it tidy up, undo anything.

The chat itself is an illustration (mockups/chat.html), with Claude's answer written to match what the
connector returns for the demo library. Everything in the library app is real: the connector address,
the sign-in page Claude opens, the passage Claude highlighted, and the History page.
"""

from urllib.parse import urlparse

from stage import PUBLIC_URL

NUMBER = 3
SLUG = "claude"
TITLE = "Ask Claude about your papers"

QUESTION = "Why are very deep networks hard to train, according to my papers?"


def answer(resnet: int, claude_ann: int, batchnorm: int, bn_ann: int) -> str:
    link = lambda article, ann: f'<a class="open" href="{PUBLIC_URL}/article/{article}?ann={ann}">Open ↗</a>'
    return f"""
    <p>Your papers give two reasons:</p>
    <ol>
      <li><b>It's an optimisation problem, not overfitting.</b> Adding layers to an already deep “plain” network
        raises the <i>training</i> error: “such degradation is not caused by overfitting”
        <span class="cite">(He et al., 2015, §1 Introduction, p. 1)</span> {link(resnet, claude_ann)}</li>
      <li><b>Layer inputs keep shifting.</b> Batch Normalization blames “internal covariate shift”: each layer's
        inputs change as the layers before it learn <span class="cite">(Ioffe &amp; Szegedy, 2015, §2, p. 2)</span>
        {link(batchnorm, bn_ann)}</li>
    </ol>
    <p>Your own note on the ResNet paper says the same: it's an optimisation problem.</p>"""


TIDY_PLAN = """
    <p>Here's a plan for your 10 papers:</p>
    <ul>
      <li><b>Foundations</b>: ResNet, Batch Norm, Layer Norm, Adam</li>
      <li><b>Language models</b>: Transformer, BERT, Scaling laws, Chain-of-thought</li>
      <li><b>Language models › Fine-tuning</b>: LoRA</li>
      <li><b>Retrieval</b>: RAG</li>
    </ul>
    <p>Shall I file them like this?</p>"""

MAYA = """
    <p>In the project “RAG assistant”, Maya highlighted that models do best when the relevant passage is at the
    <b>start or end</b> of a long prompt <span class="cite">(Liu et al., 2023, Abstract, p. 1)</span>.</p>
    <p>Maya's note: “put the best passages first or last in the prompt”, and test this on your own retrieval set
    before the client demo.</p>"""

TIDY_DONE = """<p>Done: I made 4 folders and filed all 10 papers. You can undo this on the History page.</p>"""


# The highlight the viewer scrolled to: it puts the passage 110 px below the top of the pages.
NEAREST_HIGHLIGHT = """() => {
  const top = document.getElementById('pages').getBoundingClientRect().top + 110;
  const boxes = [...document.querySelectorAll('.hl-layer .hl')].map(e => e.getBoundingClientRect());
  const b = boxes.sort((a, c) => Math.abs(a.top - top) - Math.abs(c.top - top))[0];
  const near = boxes.filter(o => Math.abs(o.top - b.top) < 80);  // the passage's other lines
  const x = Math.min(...near.map(o => o.left)), y = Math.min(...near.map(o => o.top));
  const r = Math.max(...near.map(o => o.right)), btm = Math.max(...near.map(o => o.bottom));
  return {x, y, width: r - x, height: btm - y};
}"""


def pending_consent(v) -> str:
    """A real "Connect Claude?" page: register an app and start a sign-in, as Claude does (locally)."""
    http = v.stage.http
    client = http.post("/register", json={
        "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"], "client_name": "Claude",
        "token_endpoint_auth_method": "none", "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"]}).json()
    r = http.get("/authorize", params={
        "response_type": "code", "client_id": client["client_id"], "state": "demo",
        "redirect_uri": "https://claude.ai/api/mcp/auth_callback", "code_challenge": "x" * 43,
        "code_challenge_method": "S256", "resource": f"{PUBLIC_URL}/mcp"})
    return urlparse(r.headers["location"]).path


def script(v):
    articles = {a["title"].split(":")[0]: a["id"] for a in v.api("alex", "GET", "/api/articles")}
    resnet, batchnorm = articles["Deep Residual Learning for Image Recognition"], articles["Batch Normalization"]
    claude_ann = next(a["id"] for a in v.api("alex", "GET", f"/api/articles/{resnet}")["annotations"]
                      if a.get("author") == "claude")
    bn_ann = v.api("alex", "GET", f"/api/articles/{batchnorm}")["annotations"][0]["id"]

    v.card(TITLE, "Connect once; then Claude searches, reads and cites your library",
           "Connect the library to Claude, and Claude can search, read and cite your papers: "
           "on the web, on your computer, or on your phone.")

    v.use("alex")
    v.say("Setting it up takes a minute. Your Account page shows the connector address. Copy it.",
          "1. Copy the connector address")
    v.goto("/account")
    v.spot("input[value$='/mcp']")
    v.cue(0.8).tap("button:has-text('Copy') >> nth=0", settle=0.3)

    v.say("In Claude, open Settings, then Connectors, and add a custom connector with that address.",
          "2. In Claude: Settings › Connectors")
    v.mockup("chat.html")
    v.run("mock.sheet(true)")
    v.cue(0.6).tap("#c-url", settle=0.1, fade=False)
    v.run(f"document.getElementById('c-url').value = '{PUBLIC_URL}/mcp'", fade=False)
    v.tap("#c-add", press=False, settle=0.3)

    v.say("Sign in to the library and allow access. Claude then works in your library, as you.",
          "3. Sign in and allow")
    v.chrome = "safari"
    v.goto(pending_consent(v))
    v.cue(0.5).tap("button[value=allow]", press=False, settle=0.8)

    v.say("Now just ask, in plain words.", "Ask about your papers")
    v.mockup("chat.html")
    v.type("#composer", QUESTION)
    v.tap("#send", settle=0.1, fade=False)

    v.say("Claude searches your library and answers from your papers, citing the section and page for every claim.",
          "Every claim cited: section and page")
    v.run("mock.thinking()", fade=False).wait(0.4)
    v.run("mock.tool('Searched your library')", fade=False).wait(0.4)
    v.run("html => mock.claude(html)", answer(resnet, claude_ann, batchnorm, bn_ann))
    v.cue(0.75).spot(".claude ol li >> nth=0")

    v.say("Tap Open to see the passage in the PDF, and check it yourself.", "Check the source in one tap")
    v.spot(None)
    v.chrome = "safari"
    v.tap("a.open >> nth=0", settle=0.2)
    v.wait_for(".hl-layer .hl")
    v.page.wait_for_timeout(1200)  # the viewer scrolls to the passage
    v.refresh()
    v.cue(0.7).zoom(v.page.evaluate(NEAREST_HIGHLIGHT), 2.1)

    v.say("Claude can also tidy up for you: it suggests folders and files your papers, fills in missing "
          "details, or highlights passages with a note.", "Claude can tidy up too")
    v.zoom(None)
    v.mockup("chat.html")
    v.type("#composer", "Suggest folders for my papers")
    v.tap("#send", settle=0.1, fade=False)
    v.run("mock.thinking()", fade=False).wait(0.3)
    v.run("html => mock.claude(html)", TIDY_PLAN, fade=False)
    v.cue(0.8).type("#composer", "Yes, go ahead")
    v.tap("#send", settle=0.1, fade=False)
    v.run("mock.tool('Filed 10 articles into 4 folders')", fade=False).wait(0.3)
    v.run("html => mock.claude(html)", TIDY_DONE, fade=False)

    v.say("Every change Claude makes is listed under History and undo, and one tap takes it back.",
          "Everything can be undone")
    v.chrome = "safari"
    v.goto("/history?claude=1")
    v.spot(".history-step >> nth=-1")
    v.cue(0.75).tap(".history-step >> nth=-1 >> button:has-text('Undo')", settle=0.4)
    v.spot(".notice >> nth=0")

    v.say("In a shared project, just name the project in your question. Claude reads everyone's notes there, "
          "but only changes your own.", "Works in projects too")
    v.mockup("chat.html")
    v.type("#composer", "In RAG assistant: what did Maya note on long prompts?")
    v.tap("#send", settle=0.1, fade=False)
    v.run("mock.thinking()", fade=False).wait(0.3)
    v.run("mock.tool('Searched the project “RAG assistant”')", fade=False).wait(0.3)
    v.run("html => mock.claude(html)", MAYA, fade=False)

    v.say("Connect once, ask anything, and always check the source.", "Connect once. Ask. Check the source.")
