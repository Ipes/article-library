"""The terms of use, the privacy policy, and the links to them (and to the source code) at the foot of
every page. They name whoever runs this server, so they are only online once the ARTICLEDB_OPERATOR_…
settings are filled in (config.OPERATOR).

The privacy policy describes what this program really does. Changing what is stored, for how long, or
which services are used means changing it here too, and giving both a new date."""

from html import escape

from fastapi import APIRouter, HTTPException

from . import accounts, config, journal

router = APIRouter()
UPDATED = "23 December 2026"
TRASH_DAYS = BACKUP_DAYS = journal.KEEP_DAYS  # KEEP_DAYS in compose.yaml has the same default


def online() -> bool:
    return all(config.OPERATOR[k] for k in ("name", "email", "country"))


def footer() -> str:
    links = []
    if online():
        links += ['<a href="/terms">Terms of use</a>', '<a href="/privacy">Privacy</a>']
    if config.SOURCE_URL:
        links.append(f'<a href="{escape(config.SOURCE_URL)}" rel="noopener">Source code (AGPL)</a>')
    return f'<footer class="legal-links">{" · ".join(links)}</footer>' if links else ""


def agreement() -> str:
    """Shown where a new user chooses their password."""
    return ('<p class="hint">By saving your password you agree to the <a href="/terms" target="_blank">terms of use</a>. '
            'The <a href="/privacy" target="_blank">privacy policy</a> says what happens with your data.</p>'
            ) if online() else ""


def _operator() -> str:
    o = config.OPERATOR
    number = f", company number {escape(o['number'])}" if o["number"] else ""
    address = f", {escape(o['address'])}" if o["address"] else ""
    return (f"{escape(o['name'])}{address}{number} "
            f'(<a href="mailto:{escape(o["email"])}">{escape(o["email"])}</a>)')


def _terms() -> str:
    source = (f'<p>The program itself is free software under the GNU Affero General Public License, version 3 or '
              f'later. You can get <a href="{escape(config.SOURCE_URL)}">its source code</a> and use it under that '
              f'licence; these terms are only about this service.</p>') if config.SOURCE_URL else ""
    return f"""
    <h1>Terms of use</h1>
    <p class="hint">Version of {UPDATED}</p>
    <p>These terms are an agreement between you and {_operator()}, who runs this service (“we”). The service stores
      your articles, web pages, highlights and notes, and makes them searchable.</p>

    <h2>1. Your account</h2>
    <p>You need an invitation and must be at least 18. Your account is for you alone: keep your password to yourself,
      and tell us if you think someone else has used your account.</p>

    <h2>2. Your content stays yours</h2>
    <p>Everything you put in your library remains yours, or its owner's. You allow us to store, copy, index and show
      it only as far as needed to run the service for you and the people you share it with, and to make backups. We
      don't sell it, publish it, or use it to train AI models.</p>

    <h2>3. What you may store and share</h2>
    <p>Most research articles are protected by copyright. You are responsible for what you add, so:</p>
    <ul>
      <li>only add articles and pages you are allowed to have a copy of, for example under your library's or
        publisher's licence, an open licence, or a legal exception;</li>
      <li>only put them in a shared project if you may share them with everyone in it. A licence for you or your
        institution often doesn't cover people elsewhere;</li>
      <li>don't use the service to distribute copies to others or to the public;</li>
      <li>don't store anything illegal, or personal data about others that you may not process;</li>
      <li>don't try to get into other people's libraries, and don't overload or disrupt the service.</li>
    </ul>

    <h2>4. Reporting something illegal</h2>
    <p>If you believe something stored here infringes your rights or is illegal, write to
      <a href="mailto:{escape(config.OPERATOR['email'])}">{escape(config.OPERATOR['email'])}</a>, in English or a
      language of {escape(config.OPERATOR['country'])}. Say what it is and where, why it is illegal, and how we can
      reach you. A person looks at every report. We may remove the content or block access to it, and in serious or
      repeated cases close the account. We tell the user concerned what we decided and why, and they can object by
      replying.</p>

    <h2>5. Price and payment</h2>
    <p>You pay the price and get the storage agreed when you signed up, per year and in advance. The agreement doesn't
      renew by itself: before the year ends we ask whether you want to continue, and at what price. If you reach your
      storage limit you can't add more until you free up space or take a larger plan; nothing is deleted. The price
      doesn't change during a year you have paid for.</p>

    <h2>6. Ending the agreement</h2>
    <p>The agreement ends when the year you paid for is over and you don't continue. You can stop earlier at any time
      by email, but we don't refund the rest of the year, unless the law says we must. If you are
      a consumer in the European Union, you can also withdraw within 14 days of signing up without giving a reason. We
      then refund what you paid, less a fair share for the days you used if you asked us to start straight away.</p>
    <p>We can end the agreement with 60 days' notice, and refund any time already paid for beyond that. If you seriously
      break these terms we can block your account at once; we then tell you why.</p>
    <p>For 30 days after the end you can ask us for a copy of your files, notes and highlights. After that we delete
      your library. What you added to other people's shared projects stays there, unless you ask us to remove it.</p>

    <h2>7. What you can expect from us</h2>
    <p>We run the service with care and make a backup every night, but we don't promise that it is always available or
      free of errors, and changes made since the last backup can be lost. Keep your own copy of files you can't
      replace. Search results, article details and answers from connected AI assistants can be wrong or incomplete:
      check the article itself.</p>

    <h2>8. Liability</h2>
    <p>If we are liable to you, it is for direct damage only, and for no more than you paid us in the 12 months before
      it happened. This limit doesn't apply to damage we cause on purpose or through gross negligence, or where the
      law doesn't allow it. If you are a consumer, you keep all the rights the law gives you.</p>

    <h2>9. Connected apps</h2>
    <p>You can connect your library to an AI assistant such as Claude, with your own account there. That company's
      terms then apply to what it does with what it reads. You can disconnect it on your account page.</p>
    {source}
    <h2>10. Changes and law</h2>
    <p>We tell you about changes to these terms that matter to you at least 30 days ahead. If you don't agree, you can
      cancel before they start. The law of {escape(config.OPERATOR['country'])} applies. If you are a consumer, you
      also keep the protection of the law of the country where you live, and you can go to court there.</p>"""


def _privacy() -> str:
    return f"""
    <h1>Privacy policy</h1>
    <p class="hint">Version of {UPDATED}</p>
    <p>{_operator()} runs this service and is responsible for the personal data in it (the “controller” in the
      European privacy law, the GDPR).</p>

    <h2>What we store</h2>
    <ul>
      <li><b>Your account:</b> user name, a scrambled form of your password (we can't read the password), when the
        account was made, when you last signed in, and your storage limit.</li>
      <li><b>Your library:</b> the files and web pages you add, with the text and search index made from them, and
        your folders, tags, highlights and notes.</li>
      <li><b>A history of changes</b> to your library, so that you can undo them: what changed, when, and whether you
        or a connected app did it.</li>
      <li><b>Connected apps and devices:</b> which apps you gave access, and when.</li>
      <li><b>What you send us</b> by email and, if you pay, what is needed for payments and invoices.</li>
      <li><b>Technical messages</b> about errors and indexing, which can contain user names and article numbers. We
        don't keep a log of the pages you open or the searches you do. After failed sign-ins your internet address is
        held in memory for a short time, to stop password guessing.</li>
    </ul>
    <p>There are no advertisements and no trackers. The only cookie keeps you signed in, for up to
      {accounts.SESSION_DAYS} days. Your browser also remembers settings such as the theme, and a note you haven't
      saved yet; those stay on your device.</p>

    <h2>Why</h2>
    <p>We use your data to provide the service you signed up for (performing our agreement), to keep it safe and
      working (our legitimate interest), and to keep the records tax law requires (legal obligation). We don't sell
      data, build profiles, or use your library to train AI models.</p>

    <h2>Who can see it</h2>
    <ul>
      <li><b>You.</b> Your own library is private to you.</li>
      <li><b>Members of a shared project</b> see its articles and everyone's highlights and notes in it, with user
        names.</li>
      <li><b>We</b> see how much each account stores, not what is in it. For maintenance or when you ask for help we
        have technical access to the server; we only look at the contents of a library when that is necessary, or when
        the law or a report of illegal content requires it.</li>
    </ul>
    <p>These companies process data for us:</p>
    <ul>
      <li><b>Oracle</b> runs the server, in Frankfurt, Germany.</li>
      <li><b>Cloudflare</b> passes on the traffic between you and the server, and stores the backups.</li>
    </ul>
    <p>Both belong to American groups, so data may be processed outside the European Economic Area. Their data
      processing agreements include the European Commission's standard contractual clauses for that.</p>
    <p>To fill in an article's details and citations, the server looks up its DOI or arXiv number at Crossref, doi.org
      or arXiv. They get that number, not who asked. When you save a web page by its address, the server fetches it, so
      that site sees a visit from our server.</p>
    <p>The search index is made on our own server; your articles are not sent to an AI company for it. Only if
      <b>you</b> connect an assistant such as Claude does it receive what it reads in your library to answer you, under
      your own agreement with that company.</p>

    <h2>How long</h2>
    <ul>
      <li>Your library is kept as long as you have an account.</li>
      <li>Deleted articles stay in the trash for {TRASH_DAYS} days, unless you empty it earlier. The history of changes
        and the original of a saved web page are also kept for {TRASH_DAYS} days.</li>
      <li>Backups are kept for {BACKUP_DAYS} days, so something can be in a backup for {BACKUP_DAYS} days after it was
        removed for good.</li>
      <li>When your account ends, we delete your library 30 days later, and it leaves the backups {BACKUP_DAYS} days
        after that.</li>
      <li>Invoices are kept as long as tax law requires.</li>
    </ul>

    <h2>Your rights</h2>
    <p>You can ask us to see, correct, delete or restrict your data, to get a copy of it that you can take elsewhere,
      and you can object to how we use it. Write to
      <a href="mailto:{escape(config.OPERATOR['email'])}">{escape(config.OPERATOR['email'])}</a>; we answer within a
      month. If you are not satisfied, you can complain to the data protection authority of the country where you
      live.</p>

    <h2>Security</h2>
    <p>Connections are encrypted, the server accepts visitors only through Cloudflare, every library is separate, and
      a restore from the backup has been tested. If a leak puts you at risk, we tell you as the law requires.</p>

    <h2>Changes</h2>
    <p>If we change something that matters for your privacy, we tell you beforehand and change the date above.</p>"""


def _show(title: str, body: str):
    from .webauth import _page

    if not online():
        raise HTTPException(404, "Not found")
    return _page(title, f'<div class="legal">{body}</div>', wide=True)


@router.get("/terms")
def terms():
    return _show("Terms of use", _terms() if online() else "")


@router.get("/privacy")
def privacy():
    return _show("Privacy policy", _privacy() if online() else "")
