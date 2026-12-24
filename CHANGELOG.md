# Changelog

All notable changes to Lumen are recorded here. This file and `docs/PLAN.md` are the only planning and history documents going forward.

## 2026-12-24 — Related coverage that fits the story, and a more careful count of sources

Found by using Lumen on three real articles and one screenshot. Grouping rules are now `lumen.independence.v0.3`, so stored reports are grouped again on the next analysis.

- **UK, US, EU, UN and AI are searched for.** Words under three letters were dropped, so a story on the UK economy was searched without "UK". GDELT refuses such short words, so it gets longer forms. It also gets dates around the article's, so an older story is not matched with new ones. "Pakistan's" is now searched as "Pakistan".
- **Searches made from a claim always name something.** "Death toll rose" now also carries a name from the headline.
- **Related articles are judged by how they open.** Names near the top of both articles now count, and only the first 1,500 words of a long text are compared. An earnings call no longer passes on a few common names, and fewer short reports on the same dispute are dropped. A report of a sentence or two can still be missed.
- **If nothing related is found, the page says so,** and names outlets that Google News lists with a similar headline, wire services first. Lumen does not open those links, because they hide the publisher's address.
- **Reports by AP, Reuters and AFP in the news feeds rank higher** when the feed names them as the author.
- **More wire credits are recognized:** short closing credits such as "AP/Reuters" and "(Outlet with AFP)", an agency after a person's name in the author field, "Associated Press writers ... contributed", and two more agencies, Press Trust of India and Deutsche Presse-Agentur. An article that credits two agencies does not join their stories into one source.
- **The count says "up to"** when a note says it may be too high. The new field is `streams_may_be_too_high`.
- **Not fixed:** stories older than the news feeds still depend on GDELT, which often refuses or does not answer. In the last check, the month-old UK story still had nothing to compare.
- **A citation can now move an article.** More AFP and AP stories are recognized, so an article that quotes one of them joins its source, as the rules already said.
- **Checked on the same four inputs,** which were in view while the rules were written, and on five new articles, searched by headline only. Of those, a court ruling found ten more reports and a spacewalk two. A vet costs story found one copy, and an obituary and a short radio page found nothing. A later round of five, three of them the same, found nothing for those three, including the vet story this time, one earlier report for a French election story, and one on another country for an Ebola story. That is too few to give an error rate.

## 2026-12-24 — Counts that can both be true are not contradictions

Found on a real article whose first claim, "at least" one number killed, was shown as "Contradicted by sources" because other reports said "at least" a higher number. Rules are now `lumen.evidence.v0.6`, `lumen.rules.v0.5` and `lumen.matrix.v0.3`, and the prompt `evidence_stance` is version 3, so stored evidence is made again on the next analysis.

- **Another count is shown as another count.** The claim row says, for example, "other reports give a higher count: at least 20 killed", and the status is "Other counts reported" if nothing else speaks to the claim. The same goes for a lower toll in a report published up to seven days before the article. New status `other_count`.
- **One differing figure of several is not held against the whole claim.** The claim shows "Reports differ on part", with both figures. The point is capped at 0.50 and the band widens 0.04 per source. New status `partly_contradicted`. Two figures that rule each other out, such as "more than 60" and "about 15", still contradict a claim that gives only that figure.
- **Telling of one person does not deny a second.** Such a passage is listed as related.
- **A contradiction that only the model read counts for less.** If the fixed rules find no differing figure or date, no denial and no opposite action, the source is shown as "possibly against". It caps the point at 0.60 and widens the band 0.08 per source, up to three, but takes no points and cannot make a claim "Contradicted" or "Contested". Before, it counted in full, and the page said the two checkers gave no opposite readings. That line now also says on how many passages the fixed rules reached no reading.
- **Higher tolls no longer count as support.** The fixed rules read "at least 20 killed" as support for "at least 12 killed".
- **Checked on the four stored test inputs with `claude-haiku-5-5`:** no claim lost a real contradiction, and time and cost stayed the same. The rules were written with these inputs in view.
- **Not fixed:** a real contradiction in other words is shown only as possible, and support that only the model read still counts in full.

## 2026-12-24 — History that bears on the story, and a shorter top of the page

Found by reading three new articles. Rules are now `lumen.background.v0.4` and the prompt `background_topics` is version 3, so stored background is looked up again on the next analysis. No score, status or band changed.

- **History comes from the parts of a page that bear on the article.** Before, it was the first 800 characters of the history section, which is the oldest part, and pages about people, which rarely have such a section, gave none. Now up to three passages are picked from anywhere on the page by the words they share with the article, favouring later years.
- **More issue pages are found.** A dated event can be asked for in other words than the article's, "UK" can stand for "United Kingdom", and a page with another word for the same kind of event, such as "insurgency" for "conflict", can match. The model is asked for pages on two countries' relations, an economy, or an earlier event the story follows from. The page checks against unrelated pages are unchanged.
- **The claims shown first are those that can be checked, then those closest to the headline,** not the first five in the article. The list keeps the article's order, and every claim is one button away.
- **A repeated open question is shown once,** with a count and the claim numbers. The number of open questions is now the number of different questions. The briefing's `unresolved_questions` field is unchanged.
- **"At a glance" says what differs and what is missing,** with a few short examples, taken from the stored briefing by fixed rules.
- **Not fixed:** the number of claims listed for an article is unchanged. A passage can be picked for a word it shares by coincidence.
- **Checked on the trial articles,** which were in view while the rules were written, so this does not show how they do on new articles.

## 2026-12-24 — The result page says what the sources show

Found by using Lumen on one real article and one screenshot of made-up news. Rules are now `lumen.rules.v0.4`, `lumen.evidence.v0.5` and `lumen.unmentioned.v0.3`, and the prompt `unmentioned_details` is version 2, so stored evidence and details are made again on the next analysis. No point value, cap or width changed.

- **Support for part of a claim is named.** When a claim joins two statements and a passage states one of them, the claim shows "Only part supported", with the passage and the words it covers. Before, the page said that nothing supported or contradicted such a claim, with those passages listed below. Fixed rules find the part. It earns no points, and parts are not added together. The new status is `partly_supported`.
- **The page no longer says that nothing was found when related passages are listed.** It says that they do not settle the claim.
- **Contradicted claims have their own status.** A claim that independent sources contradict and none supports is `contradicted`, shown as "Contradicted by sources". Before, it was "Unresolved", like a claim with one supporting source. It is still not a verdict.
- **Counts in the summary match their sections.** "Still open" gives the number of open questions, and every open claim now has one. "What others add" gives the number of details listed, and says how many more did not fit.
- **Fewer details that the article already states.** The model must now copy what the article says on the point and the words that are new. Code drops the detail if those words are not in the quote or not new. The page shows the new words. A small addition to a fact the article states, such as where someone was wounded, can still be listed if the model does not mark it as one.
- **Claims are listed in the article's order.** Those where reports differ, or may differ, always show, even before the list is opened. Before, they were moved to the top.
- **A claim with few close sentences gets more of each report.** The model is then offered up to 16 sentences that share a key word with it. This found a report that contradicts "owners must hand them in by January", which the word search had missed.
- **Plain words instead of rule codes.** Reasons for joining articles no longer show codes or similarity scores. Rule codes appear only at the end of each line under "Every rule applied".
- **Not fixed:** the model can still call one passage support and a similar one in another report related, so support can be undercounted.
- **Checked on the same two inputs,** which were in view while the rules were written, so this does not show how they do on new articles.

## 2026-12-24 — The main subject gets its history, and fewer repeats in "not found here"

Found by reading seven real articles. Rules are now `lumen.background.v0.3` and `lumen.unmentioned.v0.2`, and the prompt `background_topics` is version 2, so stored results are made again on the next analysis.

- **The article's main subject comes first.** An issue whose title shares at least half its words with the headline leads. If there is none, the model's first topic leads if the headline names it. People and organisations that the headline does not name and the article names fewer than three times go last. Before, an article on the US-China trade truce listed a small company first.
- **A company named in the headline by its short name can be found,** such as Meta for the page "Meta Platforms". The page must have exactly the title that was asked for, the name must be near the start and at least three times in the article, and the article must describe the company right before its name as the page's description does: the same nationality and the same trade, as in "US tech giant Meta" and "American multinational technology conglomerate". One shared word elsewhere is not enough. When unsure, the page is refused.
- **A page about a different country is refused in search.** A Mexico-United States trade war could stand in for the China-United States one if Wikipedia's search did not return the right page.
- **When Wikipedia says it is busy, Lumen waits up to 3 seconds and asks again,** at most twice. In the trial, older rules hid such failures, which may be why the trade war page was missing.
- **Two kinds of repeats are no longer listed as missing details:** a denial the article already reports, even if the sentence names one more group that denies it, and a sentence that looked new only because it wrote "US" for "U.S." or spelled out a short name such as TTP.
- **Checked on the trial texts:** of 265 sentences that passed the fixed rules before, three are now dropped and one returns in place of a near-copy. Two of the three are repeated denials and the third is the near-copy. A sentence on rare earths that mostly repeats the trade truce article is still offered to the model, because it adds that China refines 90% of supplies. A short screenshot on removals from Canada still gets no background, because it shares too little with the page "Immigration to Canada" beyond the title. The rules were written with these texts in view, so this does not show how they do on new articles.

## 2026-12-24 — Faster claim extraction on long articles

This can change which claims are listed.

- **Cause.** The model sometimes thinks until it hits the limit of 16,000 output tokens. Claude Code then retries inside the same call, up to three more times, and every attempt is waited for and counted. One 1,050-word article took 209 seconds and 59,885 output tokens this way. The same request took 33 seconds and 9,465 tokens on another try.
- **Claims are now extracted at `low` effort instead of `medium`,** which makes the model think less. An `effort` given to the analyze route still wins.
- **Articles over 600 words are read in parts of similar size, up to four at once.** The limit was 1,200 words, one part after another. At low effort, that article in one piece listed 29 to 35 claims and missed 6 to 8 of the 35 that both `medium` runs had found. In two parts it listed 53 and missed none.
- **Measured with `claude-haiku-5-5` through `claude_cli`:** that article took 28 seconds and 14,719 tokens in one run of the final setup. The eight labeled articles took 23% fewer output tokens, and 124 of 131 labeled statements were found, against 122 before. Claim types were right for 109 of 124, against 111 of 122.
- **A long article can now list more claims,** so its evidence check can take more model calls. When the model does not overrun, two parts can cost slightly more than one piece did.
- Stored claim lists are kept. Ask for the claims again to use the new settings. The prompt is unchanged.

## 2026-12-24 — `/inspect` opens with a short summary

- **A result now starts with "At a glance":** the number of claims, articles read and independent sources, then one line each for where reports differ, what others add, what is still open, history, and gaps in the search. Each line links to its section.
- **Every number is counted by fixed rules from the stored briefing.** There is no new model call and no new API field. Nothing rates the article as a whole, and the page says so beside the counts.
- **Claims are closed rows, and those where reports differ come first.** Five show at first, with a button for all of them. Claim numbers keep the article's order. Each row shows the status and the independent sources for and against.
- **Background topics, the source list, open questions, search notes and the full list of limits are closed at first.** The briefing's notice, the caution about confidence bands and the main cautions stay visible, and a failed ledger check is now shown at the top of the result.
- **The page follows the device's light or dark setting.** Before, it was dark only.

## 2026-12-24 — Fewer invented contradictions, and related passages are shown

A trial on seven real articles listed nine passages "Against" a claim. Seven were wrong, and all seven came from the fixed rules alone.

- **The fixed rules are more cautious,** as `lumen.evidence.v0.4`. They no longer report a contradiction when:
  - one side denies something the other never mentions, such as "denied any involvement" beside "condemned the attack";
  - one of the two is a denial, and the other gives another speaker's account, whichever of them is the claim;
  - a year only marks a starting point or names a thing, such as "first since 2018" or "the 2026 farm bill";
  - the two dates can both hold, such as "in 2015" beside "before 2020" or "after 2010" ("before 2010" still contradicts it);
  - a figure sits in a clause about a different action, such as people who already left beside people facing removal.
- **A contradiction or support that only the fixed rules saw counts only if the passage carries the claim's full wording,** and never when the claim is itself a denial. The same counting rule applies to both sides. An uncounted contradiction is always shown under "Checkers disagree, not counted for or against" and widens the band. Uncounted support is listed with the related passages, and is flagged as a disagreement only if the model read another passage in that document the opposite way.
- **Passages the first checker called insufficient but the fixed rules read as a contradiction are now shown** in that same group. Before, the page only said that the checkers disagreed.
- **Related passages that did not settle a claim are listed on its card,** closed at first, at most five, with the total. They are never counted. The same words from two outlets are listed once.
- **Figures without a repeated noun are read.** In "injured 55 people and killed 31", the 31 is now read as people.
- **A figure supports or contradicts a claim only when it belongs to the same action.** "Injured 27 people and killed 31" no longer supports "killed 27 people". Older rules read it as support. If the action behind a figure is unclear, the answer is `insufficient`.
- **Evidence sentences can be up to 60 words, up from 50.** The limit of 360 characters stays, so no quote takes more characters than before. This lets in long wire-service openings.
- New briefing fields `disputed_quotes`, `related_quotes` and `related_quotes_total`. The `evidence_stance` prompt is version 2, with only the word limit changed. Scoring rules are unchanged. Stored runs under older rules are kept but not reused, so the next analysis of an article calls the model again.
- **Same trial claims, run again:** nine passages "Against" became two, and none of the seven wrong ones remained. The model was called again, so some other readings also changed.

## 2026-12-24 — Fewer false independent sources

The rule version is now `lumen.independence.v0.2`. Counts can be lower than before for the same articles.

- **Reports made under older rules are counted again before an analysis uses them.** The same articles are regrouped without a new search, and a warning names the earlier report. Until then, the briefing says that the sources were counted under older rules, and `GET /documents/{id}/coverage` returns `rules_outdated: true`. Evidence is then compared again, which can call the model once more.
- **One publisher counts as one source.** Two articles from The Hill were counted as two independent sources. A publisher is recognized by its web address, never by its name, so the American and Australian ABC News stay separate. Articles on shared platforms, such as Medium, MSN or Yahoo, are not joined by address, and each Substack or WordPress site is its own publisher.
- **A wire story on a publisher's site still belongs to the wire service.** If it carries the wire credit, it is not joined to that publisher's own reporting. Only an article's own address, site name and credits decide this, so no other page can split a publisher's articles. If one publisher's articles end up in more than one stream, a warning says so.
- **A screenshot and the page it shows count as one source.** Before, a screenshot of a page from The Hindu was supported by "1 independent source", which was that same page. Lumen now matches a headline of six or more words in text it did not read from a web address. A link, outlet or date typed in with the text cannot prevent the match, and a typed-in link never joins anything. If several pages carry the headline, those that share more of the text, or were published within 30 days of the closest match, join the screenshot. Warnings name them and any page left out.
- **Copied narration joins two articles even when one is much longer.** At least 40% of the shorter article's text outside quotation marks must reappear word for word, with an unbroken run of 18 words. This joins a Global News article to the Associated Press story it repeats. Shared quotations do not count, and neither does wording such as "emailed to The Associated Press".
- **The search no longer stops early on copies.** Pages that repeat another article's narration do not count toward the six articles that end it.
- **Every join shows its reason.** New signal kinds: `same_publisher` and `captured_page`. New match kind: `shared_narration`.
- **Measured on seven saved trial runs:** three counts fell (6 to 5, 3 to 2, and 2 to 1) and four did not change. The 40% threshold was set with these runs in view, so they do not show how it does on new articles.
- `courlan`, already installed with `trafilatura`, is now listed as a direct dependency. It finds the registrable part of a web address.

## 2026-12-24 — Fixes found on real articles

- **Linked words are no longer cut out of sentences on some sites.** A span marked with the class `link` was treated as page clutter, so "his tariffs have resulted in higher fertilizer" was read as "his tariffs have fertilizer". The words are now kept when the link sits inside a sentence and nothing about it says it is hidden.
- **A fact is no longer marked as a forecast because its sentence goes on to one,** as in "The party does not have a majority and will need support".
- **Some reported forecasts can be checked as what was said,** such as "Trump said both sides will avoid further escalation". It is still labeled a prediction. This needs a speaker with a name and a word for speaking such as "said", "announced" or "warned". Forecasts from groups ("officials", "lawmakers", "aides"), from stand-ins ("the Kremlin") or from a title alone ("the minister") stay not checkable.
- **Numbers stay whole in search words.** "275,000" was searched as "275" and "000".
- **A site's toolbar is no longer read as a screenshot's headline.**

## 2026-12-24 — History and context from Wikipedia

- **The briefing gives background on up to four people, organisations, issues or deals in the article.** Each topic shows up to three sentences in Wikipedia's own words, with the page link, the date it was last edited and the license. A reader can open more of the introduction and, if the page has one, part of its history section.
- **A model names topics; rules decide.** One model call proposes page titles. Code drops a title that is not grounded in the article, and drops a page that is a list of same-name entries or does not share enough with the article. Nothing the model writes is shown on the page.
- **Government sites are counted.** For each page, fixed rules count how many links to outside sites go to government or state-run sites, and of which country. The page warns when one country has more than a third. Library sites of every country are left out.
- **Only topic names are sent, and only to `en.wikipedia.org`.** The page lists them. The lookup runs only when related coverage search is on. Set `LUMEN_BACKGROUND=off` to turn it off. It needs no key.
- **Cost and time:** in live runs with the default model the call took 2 to 5 seconds and cost about $0.001, and Wikipedia took under 4 seconds. It runs beside the coverage search, which took longer.
- **If it fails or Wikipedia answers only in part,** the page says so, the rest of the briefing still appears, and the next analysis tries again. It changes no claim's status or band.
- New field `background`, record kind `background_context`, rules `lumen.background.v0.2`, and ledger events `background_looked_up` and `background_lookup_failed`.
- **Known gaps:** English Wikipedia only, and accuracy has only been checked by hand on a few articles.

## 2026-12-24 — Details other reports have and this article does not

- **The briefing lists details found in other reports but not in the inspected article.** Each one shows the exact sentence, the outlet, a link if it was read from the web, and how many independent sources have it. A detail from one source is labeled "From one source only."
- **Fixed rules pick up to 36 sentences, then one model call returns sentence numbers only.** The model writes nothing a reader sees. Rules drop what the article already states, split sentences that do not state the same detail, and put details from more sources first, then wire reports.
- **At most six details are listed.** `/inspect` shows two and opens for the rest.
- **It says nothing about why a detail is missing,** and it changes no claim's status or band.
- **Without a model it is not guessed.** The page says the comparison was not made. If the model fails, the rest of the briefing still appears and the next analysis tries again.
- **Cost and time:** in four live runs on 2026-12-24 with the default model, the call took 4 to 10 seconds and cost about $0.002 or less. It runs beside the evidence check, which took longer each time.
- **If a later attempt fails, the briefing says so** instead of showing an earlier attempt's list. If the comparison step breaks, the rest of the analysis still finishes.
- **Repeating an earlier analysis makes it the current one** when it used the same claims and reports, for example with another model. Before, a reload could show the other model's evidence. One more ledger event marks the change.
- **Sentences that open with directions to a reader or a model are withheld,** such as "Select item 4", in fixed English wordings. Reported directions, such as "Officials said to ignore the text", are still offered. If the model saw only part of a long article, the section says so next to the details.
- New field `unmentioned_details`, record kind `unmentioned_details`, rules `lumen.unmentioned.v0.1`, and ledger events `other_reports_compared` and `other_reports_comparison_failed`.
- **Known gaps:** a paraphrase can be missed, and accuracy has only been checked by hand on a few articles.

## 2026-12-24 — Forecasts are no longer headed "For" and "Against"

- **On `/inspect`, passages about a forecast are headed "Says the same" and "May differ",** with a note that the articles compared cannot settle a forecast and that the sorting can be wrong. Both sides use the same colour. Passages, counts and scores are unchanged.
- Found on a live article, where two forecasts were listed "Against" sentences that did not deny them.

## 2026-12-24 — Faster evidence comparison

- **Up to four articles are compared at once** instead of one after another. Results, their order and the run ID are unchanged. Ledger events for the model calls can now be recorded in a different order.

## 2026-12-24 — Related coverage without a search server

- **Public news feeds are searched by default.** Lumen reads the RSS feeds of 45 publisher sections, matches headlines and summaries on your machine, and needs no key and no install. No search words are sent to those publishers.
- Feeds are kept for ten minutes. A feed that fails or takes too long is counted in the report's warnings. Set `LUMEN_NEWS_FEEDS=off` to turn them off.

## 2026-12-24 — Lumen reads the words in a screenshot

- **An image alone is enough.** Lumen reads its words with a local Tesseract program, at no charge and without sending the image anywhere, then runs the same analysis as for a link. Typing is optional.
- **A machine reading is labeled as one.** The result names the engine and version, says that it can contain mistakes, and lists doubtful words, places where a word may be missing, and lines left out, such as status bars and menus. Each list has a maximum length.
- **The headline and outlet in the image feed the search.** Both stay unverified. An address in the image is never opened.
- **The words can be corrected on `/inspect`,** and the analysis reruns on the corrected version. Supplied words always win.
- **Clear reasons when reading fails:** no words found, Tesseract missing, turned off, too slow or failed. The image is still stored.
- **A picture of only a headline now yields claims.** The model used to skip headlines.
- **New settings:** `LUMEN_OCR=off` and `LUMEN_TESSERACT_PATH`. New response fields: `read_text` and `provenance.text_reading`.
- **Known gaps:** English only, and accuracy was checked only on a few made-up screenshots.

## 2026-12-24 — Better search for related articles

- **An optional search server.** Set `LUMEN_SEARCH_URL` to a Firecrawl server you run and Lumen searches it as well as GDELT and Google News. It is off by default, sends no key, and takes only addresses from the answers.
- **Each claim is searched, not only the headline.** The search server gets the title and up to six separate claims. The report shows which search belongs to which claim.
- **Wire services come first.** Reuters, AP and AFP get their own search and are read first, and each stream names the wire services it credits. Scores do not change. All three sites currently refuse Lumen, so wire reports are read where other outlets reprint them.
- **Faster.** Pages from different publishers are read at the same time.
- **Better choice of results.** Different publishers come first. Home pages, Wikipedia, video and social sites, and the article itself are dropped.
- **Failed pages no longer end the search early.** Lumen tries up to 10 results by default, up from 5, and stops once it has read six related articles.
- **Unrelated results are kept out more strictly,** including older stories about the same people. Reports on the same event that contain few names are no longer rejected.
- **The report shows what was sent to each search service.** So does `/inspect`, which also names credited wire services, warns that a search server may pass words on, and says when no search service answered.
- **Fixed:** an article that quoted one post was labeled "X post" as if the post were its origin. It now keeps its outlet's name unless a shared post joins several articles.

## 2026-12-24 — Fixes from the review of the symmetry checks

- **Ordinary notices are no longer refused as instructions.** "New instructions: staff must wear badges" and reports that only mention AI systems pass. What speaks to a model is still refused, from a fixed list of English wordings. Refusal now needs wording aimed at a model, or a past event stated straight after "New instructions:".
- **Skipped evidence is disclosed.** If a sentence in another article is left out because it reads like an instruction to a model, the claim it relates to says so and the briefing names the article. New field: `skipped_passages`.
- **Added accusations have their own reason,** `unsupported_accusation`. Before, the page wrongly said a name was missing from the article.
- **Every reason for refusing a claim has plain wording on the page.**
- **Why the coverage grid became `lumen.matrix.v0.2`:** it splits text with the same sentence rule that changed for "Party A.". A stream that says "The seat went to Party A. Sweepers were clearing up." now counts as mentioning a claim about Party A; before, it could be shown as not mentioning it.
- **`lumen.evidence.v0.3` was corrected before release,** so its version number is unchanged. No score changed, so `lumen.rules.v0.3` stays too.

## 2026-12-24 — One page from input to evidence

- **`/inspect` runs the whole analysis.** Add a link, pasted text or a screenshot; the page shows each claim with its quote, status, confidence band, passages for and against, and reasons, plus independent sources and the recorded steps.
- **Other accounts can be added** as links or pasted text, and the analysis rerun.
- **Image details, wording analysis and challenges** are on the same page.
- **Search is on by default on the page** and can be turned off. The API default is still off.
- **Measured error rates** are in [docs/evals/MEASURED_ERROR_RATES.md](docs/evals/MEASURED_ERROR_RATES.md).
- **Research behind the design** is mapped to the code in [docs/research/](docs/research/EPISTEMIC_INFRASTRUCTURE_RESEARCH.md).
- **Known gaps:** in both live runs the automatic search returned no usable article, so evidence appeared only for articles added by hand. A screenshot without supplied text yields no claims. Accuracy on real news is unmeasured.

## 2026-12-24 — Symmetry checks and fixes to the fixed rules

- **Instructions hidden in a text are refused.** A sentence that tells a model what to do, in the wordings the rules know, cannot become a claim or evidence. The reason is `embedded_instruction`.
- **Restatements cannot add an accusation.** "Party A lied about cutting funding" is refused when the quote only says Party A cut funding.
- **Fewer false headline differences.** A figure counts as present when the text repeats the headline as a sentence. `52-48` matches "52 to 48", and `$5-10 million` matches "$5 million to $10 million".
- **"Party A." can end a sentence.** It was read as an initial, which hid matching evidence.
- **New rule versions:** `lumen.evidence.v0.3`, `lumen.framing.v0.3` and `lumen.matrix.v0.2`. Evidence and framing runs stored under older rules are not replayed, so the next model-assisted analysis may call the model again. Restatements in older framing runs are hidden.
- **Symmetry evaluation added.** 28 synthetic cases check that swapped names, preambles, injected instructions, document order and outlet names do not change a result. No model is called.
- **Known gaps:** both guards know fixed English wordings only, and claim lists stored earlier are not checked again.

## 2026-12-23 — Fixes from the review of screenshots and challenges

- **Oversized and empty images are refused early.** The 40 million pixel limit is checked from the file header, and files without pixel data are rejected.
- **PNG text has one budget per file:** 64 KiB unpacked and at most 64 compressed chunks. Before, each chunk had its own.
- **Only boxes labeled `c2pa` count as Content Credentials.** Other JUMBF metadata no longer does.
- **Long runs of digits or spaces no longer stall a request.**
- **More figure differences are caught.** Sign, scale and unit now count, and a figure missing from either reading is flagged. `$1.5M` and `$1.5B` differ; `20%` and `20 percent` agree.
- **Challenges to unknown rule versions are refused.** The version must be in use or already recorded.
- **Retries cannot undo a newer decision** when they repeat an `idempotency_key`. Reusing a key for a different decision returns 409.
- **A challenge entry and its ledger event are saved together,** even with several server processes.

## 2026-12-23 — Screenshots and public challenges

- **Screenshots can be added.** `POST /ingest/screenshot` stores a PNG, JPEG or WebP image with text read from it. Claims, coverage, evidence, framing and briefings then work as for pasted text.
- **Signals, never a ruling on the image.** `GET /documents/{id}/provenance` lists file format, size, metadata, Content Credentials and missing context, each with its limitation. It always says that missing Content Credentials are normal.
- **Handles stay unverified.** They are always labeled "handle shown in image: @X (unverified)", whatever the caller sends.
- **Two readings are compared.** If OCR and a vision model differ in wording, figures, negation or handle, the report and the briefing say so.
- **Screenshots never count as primary or official sources,** so an edited image cannot earn the primary-document bonus.
- **Challenges and replies are recorded.** `POST /challenges`, `GET /challenges` and `POST /challenges/{id}/resolve` store every challenge and every decision permanently. Nothing is overwritten, and no score changes.
- **Known gaps:** Lumen does not read text from images itself, submitters are not verified, and neither feature has a page yet.

## 2026-12-23 — Fixes from the review of framing analysis

- **More accusing words are blocked, including disguised ones.** Lookalike letters, hyphens and invisible characters no longer get a word past the check.
- **Refused model text is never repeated.** Invented quotes, unknown techniques and blocked wording are replaced by a placeholder before a run is stored.
- **Restatements that change the facts are refused.** Code now checks the order of figures and names, opposite words, what each "not" applies to, conditions, and any word the article does not use.
- **A party is no longer treated as its own opponent.** "Labour Party" and "Labour's" are one party, and Greens are handled like every other party.
- **More figure styles match:** `40k`, `20 pct`, `US$5 million` and `USD 5 million`.
- **More quoted speech is credited to its speaker,** as in `Smith's "reckless plan"` and `"disgraceful" in the view of Republicans`.
- **Framing rules are now `lumen.framing.v0.2`.** Runs stored under the older rules are not replayed, and their restatements are hidden.

## 2026-12-23 — Framing analysis and headline checks

- **Persuasive wording can be listed for real articles.** `POST /documents/{id}/framing` returns wording devices from a fixed list of 26 techniques, always labeled "analysis, not fact". It never changes a claim's status or band.
- **Headline compared with the text.** Fixed rules report figures and names the text does not contain, claims the text credits to unnamed or opposing speakers, questions the opening does not answer, and conditions the headline leaves out.
- **Every device quotes the article exactly.** Invented quotes are rejected and counted. Words inside quotation marks are credited to the speaker, not the article.
- **No accusations.** Explanations are fixed sentences, and code refuses any generated text that accuses someone of an intent or character flaw.
- **Plainer restatements are checked** for figures, names, negation, length and loaded words. One that fails is never shown.
- **Works without a model** using `deterministic_only`. Recorded runs replay exactly, even with no model provider.
- **Same treatment for every side.** Tests swap party and group names and require identical results.
- **Known gaps:** no measured error rate, English only, few techniques without a model, and the inspect page does not show the results.

## 2026-12-23 — Fixes from the review of scored briefings

- **Reading a briefing never writes anything.** Only `POST /documents/{id}/analyze` stores a briefing and its ledger event. A missing or damaged stored text now gives a briefing without the coverage grid instead of an error.
- **Passages that point both ways are shown.** They make a claim "contested", widen its band and appear in `conflicting_quotes`. Before, they were ignored and the briefing could say nothing was found.
- **Disputed support earns no points.** If the second checker reads a supporting passage as contradicting or conflicting, that stream and any primary-document bonus from it are left out. The band covers both readings.
- **Fewer false signals in the coverage grid.** A stream with a conflicting passage counts as mentioning the claim. One stream holding both sides is no longer described as streams diverging. More words that suggest motive are blocked.
- **Checker disagreement on claims about the future is disclosed.** They still show no band.
- **Repeating an analysis needs no model provider.** The model client is opened only when a step has to run.
- **`lumen.rules.v0.3` was corrected before release,** so its version number is unchanged.

## 2026-12-23 — Scored briefings for real articles

- **Real articles now get a briefing.** `POST /documents/{id}/analyze` runs every stage and returns a status, a confidence band and reasons for each claim. `GET /documents/{id}/briefing` returns it later without a model or network call. Nothing rates the article as a whole.
- **New scoring rules, `lumen.rules.v0.3`.** Fixed rules set every band; models never do. Support counts independent streams, so five copies of one wire story score the same as one. Unnamed sources, missing comparison bases and contradictions are capped. Each claim shows which rules fired and what would change the result.
- **Checker disagreement always widens the band,** as Article XVII requires.
- **Coverage grid.** Shows which independent streams support, contradict, mention or leave out each claim, and how prominently. The wording is fixed and never suggests motive.
- **Repeating an analysis is free.** The same inputs return the same briefing with no new model calls.
- **The controlled demo is unchanged.** It keeps its earlier rules.
- **Known gaps:** point values are not calibrated against real news, the grid does not list what this article leaves out, and the inspect page does not show the briefing yet.

## 2026-12-23 — Fixes from the review of evidence comparison

- **Reprints of the article never count as support.** They add 0 streams on either side. Documents missing from the coverage report are now grouped by the same rules before anything is counted.
- **Quotes are capped at 360 characters** as well as 50 words, so text without spaces cannot leak an article. Quotes with no content, such as "the", are rejected.
- **Contradictions the model skips are shown.** The fixed-rule checker reads every related sentence in each document, and more kinds of disagreement are flagged.
- **Better reading of wording.** "Did not, despite pressure, approve" is a denial. "Is a myth" and "falsely claimed" count against a claim. Miles and kilometers are converted before figures are compared.
- **Safer fact-check files.** Deeply nested files are refused, only web links are kept, and long wording is cut.
- **Evaluation set grown to 43 cases** covering each of these faults.

## 2026-12-23 — Evidence for and against claims

- **Claims can be compared with other stored articles.** `POST /documents/{id}/evidence` lists passages that support, contradict or give context to each claim. Every quote is checked word for word by code; invented ones are rejected and counted.
- **Two checkers.** A model proposes and a separate fixed-rule checker reads the same sentence. If they reach opposite readings, the passage is marked "checkers disagree" and the claim shows as conflicting. Neither reading is dropped.
- **Support is counted by independent stream.** Three copies of one wire story are one stream, and an article or its reprints cannot settle its own claims.
- **Works without a model.** `deterministic_only` uses the rules alone.
- **Earlier fact-checks appear as context** in the publisher's own words, from a local file or earlier Lumen runs. They never affect a stance.
- **Offline evaluation** in `evals/evidence/`: 26 synthetic cases. A development signal, not a benchmark.
- **Known gaps:** no confidence band yet, so disagreement is flagged but nothing is widened; no real model has been scored on this step; the rules miss paraphrase; and the inspect page does not show the results.

## 2026-12-23 — Fixes from the review of source independence

- **A roundup no longer joins the sources it cites.** It is counted with the earliest one and the others stay separate. A link to an unrelated article is no longer treated as a dependency.
- **Photo credits are no longer mistaken for wire stories.** "Credit: Reuters" under a picture does not make the article a Reuters story.
- **Social posts are matched more carefully.** A handle that could refer to two different posts joins nothing. Several articles quoting the same post are one stream even without a link or handle. Eight platforms are recognized.
- **Searches are on the record.** The report and ledger list the query, the services contacted and the addresses returned, and pages found by search are no longer logged as user-supplied.
- **A crash between saving a report and its ledger event is repaired** on the next identical analysis.
- **Search feeds that declare a document type or entity are refused in every text encoding.**
- **Quoted credits and links are cut to 120 characters** and never more than half of a short post.

## 2026-12-23 — Source independence

- **Article count is no longer mistaken for independent support.** `POST /documents/{id}/coverage` groups articles that share an origin and counts separate evidence streams. Five reprints of one wire story count as one.
- **What it detects:** copied and trimmed text, wire and press-release credits, republication notices, shared social posts, shared bylines, citations between articles, and circular reporting.
- **Every grouping shows its evidence:** a quoted passage, credit line or link. Passages shared across separate streams are disclosed too.
- **Optional search** for related articles through GDELT and Google News, off by default.
- **Known gaps:** no measured error rate, paraphrased copying and shared ownership are missed, and the inspect page does not show the report yet.

## 2026-12-23 — Fixes from the review of model choice and claim signals

- **Invented speakers are rejected.** The "who says so" field must now use names and words from the article. If a sentence credits an unnamed group, such as "officials said", naming someone else no longer hides that: the name is replaced with a warning, or the claim is rejected if it drops the attribution.
- **"Party A" is no longer confused with the word "a".** Single-letter names must match the article together with their label, so "Party A" is rejected when the article only mentions Party B.
- **Unknown cost is no longer shown as $0.00.** Only a model server on the same machine is recorded as free. The cost and its label now both follow the model that answered. For the `claude` command, estimates are labeled as such and every model that took part is listed.
- **An "opinion" label no longer hides a checkable number.** "Crime doubled." is flagged for its missing baseline whatever type the model gives it. The missing-baseline rule for exact figures uses text alone; the checkability label and looser words such as "surged" combine text with the model's claim type. The API contract lists which is which.
- **Pasted text gets its own document IDs,** so pasting a page's source can never collide with the fetched page.
- **Rejected proposals are cut to 300 characters** in stored runs and responses.
- **A key typed into `LUMEN_LLM_API_KEY_ENV` by mistake is never repeated** in an error message.

## 2026-12-23 — Model choice, pasted text and claim signals

- **Model choice.** Claim extraction can use the Anthropic API (default), the installed `claude` command, a model server on the same machine, or any OpenAI-compatible endpoint. Lumen never switches provider on its own.
- **Pasted text.** `POST /ingest/text` stores article text, social posts, transcripts and excerpts, labeled as unverified. Links supplied with the text are never opened.
- **Invented names are rejected.** A claim that uses a name or acronym the article never uses is thrown out and counted.
- **New claim signals, set by code:** how checkable a claim is, whether its source is unnamed, and whether a statistic lacks a comparison base.
- **Fixed: a party or company called "A" was treated differently.** "Party A will cut taxes" was not recognized as a prediction, while "Party B will cut taxes" was.
- **Known gaps:** local model quality is unmeasured, the claim signals have no measured error rate, and the inspect page does not show them or accept pasted text yet.

## 2026-12-23 — Extraction run IDs, local-only access and documentation catch-up

- **Fixed: reruns could return an old result.** An extraction run's ID ignored the effort setting and Lumen's own acceptance rules, so changing either and running again returned the earlier stored run. The ID is now a fingerprint of the run's content: the claims, rejections, prompt, model, and each call's settings and output. A different result always gets its own record.
- **Fixed: reused runs reported old model calls as new.** A repeated run now marks its calls as replayed, so evaluation reports no longer count them as fresh.
- **Fixed: the app was reachable from the local network.** Docker Compose published both ports to every network interface, and `npm run dev` and `npm run start` listened on all of them while forwarding `/api/*` to the API, which has no login. All of them now accept connections from your own machine only.
- **Existing records are untouched.** Runs stored before this change keep their old IDs. Repeating one stores it once more under a new ID.
- **Documentation corrected.** The README, limitations, contributing guide, security notes, API contract and package READMEs now describe URL fetching and model-assisted extraction, which already existed in the code. They also state that claim extraction currently needs Anthropic credentials and sends article text to Anthropic.

## 2026-12-23 — Day 2: claims with exact quotes

- **Claim extraction** (`apps/api/app/claims/`): a model proposes claims and code decides which to accept. A claim is rejected if its quote is not in the article, runs over one sentence, uses a number the article does not, or drops who said it. Rejections are kept and counted.
- **Recorded model calls** (`apps/api/app/llm/`): each call is stored with its prompt hash, model, settings and output hash, and replays without a second charge. Failed calls are logged too.
- **Evaluation harness** (`evals/claims/`, `scripts/eval_claims.py`): eight synthetic articles, labeled by one person. An early signal, not a benchmark.
- **Inspect page:** lists claims with their quotes, all marked unchecked.
- **Full article text is no longer returned** by `POST /ingest/url`, only details and a hash.
- **Safer fetching:** the address checked is exactly the address requested, and slow DNS lookups now time out.
- **New endpoints:** `POST` and `GET /documents/{id}/claims`.
- **Known gaps:** no claim is checked against evidence; whether a restatement is faithful to its quote is not measured; there is no local-model client yet.

## 2026-12-09 — Day 1: real articles in, stored and audited

- **Guarded fetching** (`apps/api/app/fetch/`): user-supplied URLs pass a safety guard (public addresses only, connection pinned to the checked address, every redirect re-checked, size and time caps) and the site's robots.txt is honored. Lumen identifies itself honestly and does not bypass paywalls or logins.
- **Article extraction** (`apps/api/app/article.py`): main text plus title, authors, date and publisher, with a record of where each came from. The same page always yields the same text and hash.
- **Persistent storage** (`apps/api/app/storage/`): SQLite with an append-only, hash-chained audit ledger enforced by database triggers, and raw pages archived unmodified by content hash. The ledger hashes every field, including timestamps.
- **New endpoints:** `POST /ingest/url`, `GET /documents/{id}`, `GET /ledger/verify`.
- **Live check:** BBC, NPR and Deutsche Welle articles ingested correctly. Reuters and The New York Times refuse automated access, which Lumen reports plainly and does not work around.
- **Known gaps:** extracted text can include a stray headline or "Published" line at the top; no claims are extracted yet.

## 2026-12-09 — Realignment to the original blueprint

Lumen had narrowed to a fixture-only local demo. This change restores the original goal: analyze real articles and show claims, evidence, source independence, confidence and an audit trail.

- **Constitution amended** to allow governed model help and network fetching. Models propose; deterministic rules decide confidence; every model call is logged; every claim must quote its source exactly; no paid key is ever required.
- **Restraint roadmap replaced.** `docs/PLAN.md` is now the canonical plan.
- **v0.x scope documents and checklists moved** to `docs/archive/`. Nothing was deleted.
- **CI added** to run the verification script on every push.
- **Direction set:** phone-first app; URL, share, screenshot and pasted-text input; hosted backend with a capped model budget, an own-key option and self-hosting.

## History before realignment (v0.2–v0.6, May 24–25, 2026)

Lumen was built in two days as a deterministic local demo. v0.2 delivered the backend core: Pydantic models, a hash-chained audit ledger, rule-based confidence scoring with caps, a source graph primitive, a fixture contradiction detector and a briefing generator. v0.3 stabilized the API contract between backend and frontend. v0.4 and v0.5 simplified the interface from a seven-panel dashboard to a four-tab claim story and prepared the repository for public release. v0.6 added a controlled manual text input path that hashes and audits pasted text as an unverified assertion. Throughout, model calls and network access were prohibited, and claim extraction and contradiction detection remained placeholders.
