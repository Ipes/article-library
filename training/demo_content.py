"""What the demo library holds besides the papers: folders, tags, highlights and notes, the shared
project "RAG assistant" with the colleague's papers and highlights, and changes Claude made through the
connector. Each step goes through the web API or the connector, the way people and Claude make them,
so the History page shows them as theirs.

Quotes must be copied word for word from the papers (whitespace and typographic quotes don't matter).
"""

from __future__ import annotations

from demo_library import COLLEAGUE, ME, PROJECT, Claude, highlight, upload, wait_until_indexed


def populate(data, me, them, ids):
    mine = data / "users" / ME

    # Claude filed the papers into folders when Alex asked it to ("Suggest folders for my articles").
    claude = Claude(data, ME)
    claude("organize_articles", moves=[
        {"folder": "Foundations", "article_ids": [ids[k] for k in ("resnet", "batchnorm", "layernorm", "adam")]},
        {"folder": "Language models", "article_ids": [ids[k] for k in ("attention", "bert", "scaling", "cot")]},
        {"folder": "Language models › Fine-tuning", "article_ids": [ids["lora"]]},
        {"folder": "Retrieval", "article_ids": [ids["rag"]]},
    ])

    for key, tags in {"resnet": ["vision"], "batchnorm": ["normalisation"], "layernorm": ["normalisation"],
                      "attention": ["transformers"], "bert": ["transformers"], "lora": ["fine-tuning"],
                      "rag": ["retrieval"], "cot": ["prompting"]}.items():
        me("PATCH", f"/api/articles/{ids[key]}", json={"tags": tags})

    # Alex's own reading: highlights and notes.
    highlight(me, mine, ids["resnet"], "Instead of hoping each few stacked layers directly fit a desired underlying "
              "mapping, we explicitly let these layers fit a residual mapping.",
              "Core idea: learn the difference F(x) = H(x) − x, not H(x) itself.")
    highlight(me, mine, ids["lora"], "We hypothesize that the change in weights during model adaptation also has a "
              "low “intrinsic rank”, leading to our proposed Low-Rank Adaptation (LoRA) approach.",
              "Why fine-tuning can be this cheap.")
    highlight(me, mine, ids["batchnorm"], "We define Internal Covariate Shift as the change in the distribution of "
              "network activations due to the change in network parameters during training.", color="yellow")
    me("PATCH", f"/api/articles/{ids['resnet']}", json={
        "notes": "Use for the depth argument in our methods section.\n"
                 "Deeper plain networks get worse *training* error, so it's an optimisation problem, "
                 "not overfitting. Compare with Batch Normalization."})
    me("PATCH", f"/api/articles/{ids['rag']}", json={
        "notes": "Starting point for the client's assistant: retriever + generator, trained end to end."})

    # Claude highlighted a passage for Alex while answering a question.
    claude("add_annotation", article_id=ids["resnet"],
           quote="Unexpectedly, such degradation is not caused by overfitting, and adding more layers to a "
                 "suitably deep model leads to higher training error",
           note="The key observation: very deep plain networks are harder to optimise; they don't overfit.")

    # The shared project: Alex made it, added Maya, and copied two papers in (with Alex's notes).
    pid = me("POST", "/api/projects", json={"name": PROJECT})["id"]
    me("POST", f"/api/projects/{pid}/members", json={"username": COLLEAGUE})
    me("POST", "/api/copy", json={"to_project": pid, "ids": [ids["rag"], ids["attention"]], "include_notes": True})

    # Maya added her own papers to the project, read them and left highlights and notes.
    print("uploading the colleague's papers into the project")
    theirs = upload(them, ["dpr", "lost"], project=pid)
    wait_until_indexed(them, project=pid)
    project = data / "projects" / str(pid)
    by_title = {a["title"]: a["id"] for a in them("GET", "/api/articles", params={"project": pid})}
    rag = next(i for t, i in by_title.items() if t.startswith("Retrieval-Augmented"))
    retrieval = them("POST", "/api/folders", params={"project": pid}, json={"name": "Retrieval"})["id"]
    context = them("POST", "/api/folders", params={"project": pid}, json={"name": "Long context"})["id"]
    them("POST", "/api/articles/move", params={"project": pid},
         json={"ids": [rag, theirs["dpr"]], "action": "add", "folder_id": retrieval})
    them("POST", "/api/articles/move", params={"project": pid},
         json={"ids": [theirs["lost"]], "action": "add", "folder_id": context})
    highlight(them, project, theirs["lost"], "performance is often highest when relevant information occurs at the "
              "beginning or end of the input context, and significantly degrades when models must access "
              "relevant information in the middle of long contexts",
              "So: put the best passages first or last in the prompt.", project=pid)
    highlight(them, project, theirs["dpr"], "retrieval can be practically implemented using dense representations "
              "alone", "Dense retriever beats BM25 here. Worth trying for the assistant.", project=pid)
    highlight(them, project, rag, "Hybrid models that combine parametric memory with non-parametric (i.e., "
              "retrieval-based) memories", "This is the architecture we're proposing to the client.", project=pid)
    them("PATCH", f"/api/articles/{theirs['lost']}", params={"project": pid}, json={
        "notes": "Test this on our own retrieval set before the client demo: order of passages matters."})
    them("PATCH", f"/api/articles/{rag}", params={"project": pid}, json={
        "notes": "Agree with Alex. Their RAG-Sequence variant fits our use case best."})
