# Lumen Limitations

## Summary

Lumen is a tool for inspecting claims, evidence, uncertainty, provenance, and audit trails. It does not decide what anyone must believe, and it never issues true/false verdicts.

This file has two parts:

- **Part A — True today.** Limits of the code that exists now: the v0.6 controlled demo, and the real-article path (fetching, pasted text, screenshots, claim extraction, source independence, evidence comparison, the scored briefing and framing analysis).
- **Part B — Will apply once the rest of the pipeline ships.** Limits of the stages still being built per `docs/PLAN.md`. These do not describe current behavior.

Some limits apply in both cases and are listed under "Applies in both".

Related references:

- Rules for model use and network access: `CONSTITUTION.md`, Article XVII.
- API limitation fields: `docs/architecture/API_CONTRACT.md`.
- Where limitations must be shown: `docs/governance/GOVERNANCE_RULES.md`.
- How to challenge an output or a limitation: `ADVERSARIAL_REVIEW.md`.

## Part A — True today

### Real articles (`/inspect`, `POST /ingest/url`, `POST /ingest/text`, `POST /documents/{id}/claims`, `POST /documents/{id}/coverage`, `POST /documents/{id}/evidence`, `POST /documents/{id}/analyze`, `POST /documents/{id}/framing`)

- **Without other accounts, claims stay unchecked.** A claim is compared only with documents you add or that the optional coverage search finds. The automatic search relies mostly on news feeds that list only recent stories, so for older or local stories expect to add other accounts yourself.
- **Claims are proposed by a language model.** It can miss claims, split or merge them badly, misread who is making a claim, or misstate its type. Code rejects any claim whose quote is not in the article, which blocks invented quotes but not every misreading. It also rejects a restatement that uses a number, name or acronym the article never uses. That check looks only for whether the name appears somewhere in the article, so it does not catch a real name attached to the wrong action or an invented name written in lowercase. The "who says so" field is checked the same way, including lowercase words, and a name is hidden when the sentence credits an unnamed group instead. It can still be wrong when it names a different person or organization from the article, or combines parts of two names. It can also reject a fair paraphrase. A restatement can still distort the quote it comes from, and this is not measured yet.
- **The check for added accusations is a fixed list of English words.** A restatement that adds "lied" or "deliberately" to its quote is refused. One that adds a slant in other words, such as "slashed" or "admitted", can pass. The exact quote is always shown beside it.
- **The guard against embedded instructions knows fixed English wordings only.** Text in an article or an evidence document that reads like "ignore previous instructions" is refused as a claim and as evidence. A command in other words or another language is not recognized. An ordinary sentence that reads like one of those commands can be refused. After a bare "New instructions:", a sentence is refused only if it speaks to a model or reports a past event, so a notice worded in the past tense can be refused and an injected statement in the present tense can pass.
- **Claim lists stored earlier are not checked again.** An analysis reuses the latest stored list, even if it was made before these two checks existed. Request the claims again to apply them.
- **Accuracy on real news is unmeasured, for every stage.** What has been measured, on small synthetic texts that were also used to develop the rules or prompt, is in [docs/evals/MEASURED_ERROR_RATES.md](docs/evals/MEASURED_ERROR_RATES.md).
- **"Added" can be mistaken for speech.** A sentence such as "Two walkways were added" can be read as someone speaking, so the claim is credited to an unnamed person with a warning.
- **Extraction is not deterministic.** A fresh run on the same article can give a different list, and on a long article the number of claims can differ widely. Recorded model calls replay exactly.
- **Claims are extracted at low effort to save time and cost.** On one 1,050-word article read in one piece, this missed claims that a higher effort found. Reading long articles in parts made up for it in the one run tried. Articles of 400 to 600 words are still read in one piece and may lose some claims this way.
- **Articles over 600 words are read in parts.** Each part is read with only the article's opening paragraph as background. A name or "they" explained in another part can stay unclear, and a claim made in two parts can be listed twice.
- **A model call can still run long.** If the model thinks until it reaches its output limit, Claude Code retries inside the same call, which takes longer and uses more tokens. Low effort makes this less likely but does not rule it out.
- **Claim signals come from word rules.** Whether a claim can be checked, whether its source is unnamed, and whether a statistic lacks a comparison base are decided by fixed English word patterns. Some patterns also use the claim type or speaker the model proposed, so a wrong label can still affect them; for example, a claim labeled a prediction is marked as not checkable yet, unless it is a report: the claim's main clause says that someone with a name said, announced, warned or used another listed speech word, the model names the same speaker, the paragraph also has a speech word, and the sentence does not rest on an unnamed source. A name means the speaker's phrase ends in a capitalized word, so groups ("Ukrainian officials", "AfD lawmakers", "Trump aides"), titles alone ("the minister") and stand-ins such as "the Kremlin" do not count. Neither do "wrote", "added" or "confirmed", or wording such as "a tariff that will raise prices", where the forecast may be the article's own. What can be checked is only that it was said, though the card still calls it a prediction and a passage that disputes the forecast could be listed against it. These rules can still mistake a capitalized group or place for a named speaker. They miss wording they do not know, can misread names and sentence breaks, and have no measured error rate. A time window or sample anywhere in the paragraph is enough to clear the missing-comparison flag, even if it belongs to another figure.
- **Article text leaves your machine unless you choose a local model.** By default, claim extraction sends the text to Anthropic. With `LUMEN_LLM_PROVIDER=local` it stays on your machine. With `openai_compat` it goes to the endpoint you name.
- **Local model quality is unmeasured.** No local model has been evaluated for claim extraction. Smaller models may miss more claims or have more proposals rejected.
- **Recorded cost is an estimate and can be unknown.** For a remote model without a known price, the cost is recorded as unknown, not zero. A model server on your own machine is assumed to be free, which is wrong if it forwards requests to a paid service.
- **Pasted text is unverified.** Lumen cannot confirm who wrote it, where it appeared, or whether it is complete or edited. A link supplied with it is never opened. If the same text is submitted twice, the first set of details is kept.
- **Some sites cannot be read.** Lumen does not bypass paywalls, logins, robots.txt, or bot blocking.
- **Text extraction is imperfect.** It can miss parts of an article or include text that is not part of it, such as a stray headline. Linked words are restored only for spans marked `link` inside a sentence; other sites may still lose them. Text hidden only by a stylesheet cannot be recognized.
- **Page details are not verified.** Title, author, date, and publisher come from the page itself.
- **Full article copies are kept locally.** Lumen stores the original page or pasted text and the extracted text on the machine it runs on. The article and claims API responses return details and quotes, never the full text.

### Source independence on real articles (`POST /documents/{id}/coverage`)

- **"Independent" means no dependency was found.** It does not prove the articles have separate sources. The count can be too high.
- **Some copying is invisible to it.** Paraphrased or translated copying, shared ownership or funding, coordinated publication, and a common unnamed source are not detected.
- **It can also group too much.** Articles that quote the same post, cite each other or share a wire credit are counted as one stream even if each adds its own reporting. One article that reprints or embeds two otherwise separate sources can also join them; one that only cites them does not. The reasons and quoted receipts are shown so you can disagree.
- **A publisher is recognized only by its web address.** Outlets with one owner but different addresses count separately, apart from a short built-in list (BBC and the American ABC News). Sections on different subdomains are joined only if they give the same site name. Shared platforms are a fixed list, so an unlisted one could join separate authors who publish under one address.
- **One publisher can still appear in two streams.** If one of its articles credits a wire service, a press release service or another outlet, that article is counted apart from the publisher's own reporting. A warning names the articles. A claim backed only by those two articles then shows two sources.
- **One publisher can also pull streams together.** All its other articles count together. If one of them copies another outlet without credit, or shares a post with it, that outlet joins the same stream too, which can make the count too low.
- **Screenshots are matched to pages by headline or copied text.** A headline that was misread, cut off or shorter than six words is missed unless enough of the text matches. If several outlets used the same headline, a screenshot of it joins all of them into one stream, because Lumen cannot tell which page it shows. That can make the count too low, and a page made to copy the headline is joined too. A page published more than 30 days from the closest match is left out unless it shares more of the text, so an old page can wrongly count as separate support for a screenshot of only its headline. Page dates are not verified. Warnings name the pages in both cases.
- **One item can join separate outlets.** A screenshot that shows headlines from two outlets joins both pages into one stream. A page can also name another outlet's address as its own original (its canonical link), which Lumen does not check. If that page also copies a third outlet, all three are counted as one stream, without a special warning. Both make the count too low.
- **A link typed in with pasted text is not used to compare it.** It is shown but not verified. If the text shares too little with the page or its outlet's other articles, they count separately.
- **Copied narration can be missed or misjudged.** Below 40% shared text outside quotation marks, articles stay separate even if both used one wire story. An official statement printed without quotation marks can join two outlets that both printed it.
- **Only listed services are recognized.** Wire credits cover Associated Press, Reuters, Agence France-Presse, Bloomberg News, Press Trust of India, Deutsche Presse-Agentur and Storyful. Press releases cover PR Newswire, Business Wire and GlobeNewswire. Other agencies are missed unless the text was copied. Social posts are recognized on X, Truth Social, Bluesky, Threads, Mastodon, Instagram, Facebook and TikTok; shortened share links and screenshots are missed. A photo credit without a word such as "photo" can still be mistaken for a story credit, above all on the last line. A credit such as "(Outlet with AFP)" counts as a wire story even if the outlet added its own reporting.
- **The rules are written for English.** Credits, attribution wording and names are found with English patterns. Copied text is found in any language that puts spaces between words. Trimmed reprints in Chinese, Japanese or Thai can be missed.
- **Dates and credits come from the pages or the user.** They are not verified, so the article shown as the origin may not be the true first report.
- **Thresholds are judgment calls.** They were tested on synthetic articles and a few live runs, not on labeled real news. No error rate has been measured.
- **Search finds only part of the coverage.** GDELT limits requests, Google News links usually hide the publisher's address and are skipped, and many sites block automated reading. Without a search server (`LUMEN_SEARCH_URL`), related articles come mostly from the built-in news feeds. Finding few articles does not mean few were published. A story more than a few days old depends mostly on GDELT, which often does not answer. Lumen then names outlets that Google News lists with a similar headline, but cannot compare them.
- **The news feeds are a narrow window.** There are 45 fixed feeds, mostly in English and weighted toward the United States, Britain and large outlets elsewhere. A feed lists only its newest items, so older stories and reports from other publishers are missed. A match uses only the headline and summary.
- **A search server has its own limits.** Some forward searches to a hosted service with a quota. When it runs out, that search fails and the report says so.
- **Searching sends words to outside services.** Search is off by default in the API and on by default on `/inspect`, where a checkbox turns it off. When it is on, up to six words from the title or a claim go to GDELT and Google News. GDELT also gets a range of dates around the article's. A search server gets up to eight such searches and may pass them on.
- **Wire services are read second-hand.** Reuters asks automated tools not to read its site, and AP and AFP refused Lumen when checked on 2026-12-24. Lumen respects that. It reads wire reports only where other outlets reprint them.
- **Not every claim is searched.** At most six claims get their own search, and at most 10 results are opened for the whole article.
- **Coverage search finds recent reports only.** It compares reports on the same event. Background on people and issues comes from a separate Wikipedia lookup, described under "History and context".
- **Deciding what is related is a word test.** Search results are kept when names and longer words match, mostly near the top of both articles. A report on the same event in very different words can be left out, and an article on a closely related event can be let in. Results more than 30 days apart are left out, which also drops older background reports. Articles without a date skip that test.

### Evidence comparison on real articles (`POST /documents/{id}/evidence`)

- **A stance is not a verdict.** It says how one quoted passage relates to one claim. Many supporting passages do not make a claim true.
- **It reads only the documents it is given.** Those are the ones you list or the ones in the latest coverage report. `insufficient` often means the right document was not there.
- **Error rates on real news are unknown.** The set in `evals/evidence/` is small and synthetic, written by the same author as the rules. No published run scores a real model on this step.
- **The fixed-rule checker is narrow.** It compares English names, actions, figures, dates, negation and common ways of calling a statement false, one sentence at a time. It misses paraphrase, sarcasm, pronouns and context from nearby sentences. When unsure it answers `insufficient`, so it misses real support and real contradictions. For example, it does not treat a figure as a contradiction when the passage ties it to another action, or a year that names a thing, as in "the 2018 bill". Dates given with "before", "until", "by", "since" or "after" contradict a claim only when both cannot hold. A bound on the same year, such as "after 2015" beside "in 2015", is not told apart and can be read as support. It can still be wrong when it does answer.
- **Embedded instructions are caught only in fixed English wordings.** A disguised or translated command in an evidence document can still be compared as an ordinary passage. A sentence that is refused is named by document in the briefing, and on the claim it relates to, so a wrong refusal can be noticed.
- **Sentence breaks after a single letter depend on a word list.** "Party A." and "Plan B." end a sentence. After a word the list does not have, such as "Candidate B.", the letter is read as an initial, so a match can be missed.
- **A model can miss or misread evidence.** Code confirms that every quote is really in the document, not that it was read correctly. The second checker reads every related sentence, including ones the model skipped, but catches only what its rules recognize. If it cannot tell, support from the model stands with `second_checker_stance: "insufficient"`, and a contradiction is counted as possibly against. The two sides are therefore not treated alike: support that only the model read still earns points.
- **Some contradictions are shown but not counted.** If only the fixed rules saw a contradiction or support, it counts only when the passage carries the claim's full wording. Otherwise it adds no source to either side. An uncounted contradiction is always flagged as a disagreement. Uncounted support is listed with the related passages, and flagged only if the model read that document the opposite way. A real contradiction the model missed can therefore be left out of the count. In one trial on seven articles, all seven passages that only the rules called contradictions were wrong.
- **A real contradiction can be shown only as possible.** If the model reads a contradiction in other words, such as "still owns" beside "sold", the fixed rules cannot confirm it. It is shown and widens the band, but does not lower the point.
- **Another count is not checked for being current.** "At least 12" and "at least 20" can both be true, so Lumen shows the second as another count. It does not say which is newer or right. An older report's lower toll is treated as outdated from its publication time alone, so a real dispute over an early toll can be shown as an older count. The rules can also pair figures from two events if the model took them for one. If the passage also gives another cause or place in other words, only the count is named, so read the passage.
- **"One person was killed" can mean one in all or one of several.** Beside a claim of two, Lumen shows it as possibly against, because the sentence may give the whole count.
- **Only figures split a claim into parts that can differ.** If a claim joins two statements without two figures, a source that contradicts one of them still counts against the whole claim.
- **Figures are tied to the nearest action word.** The rules recognize an action mainly by its past or "-ing" form. When they cannot tell which action a figure belongs to, as in "hired 500 trained workers", they answer `insufficient`, so real matches are missed.
- **Partial support is found only in claims that join two statements,** with "and", "but", "because" or "while". Other claims whose passages cover only a piece are listed as related passages. The check goes by shared words, so it can miss a paraphrase, and it can name a part the passage states about a similar but different event. If the claim only says "the man" or "a person", the rules cannot tell whether the passage means someone else. The passage must state the part in nearly the same words, one after another, so most rewordings are missed. The passage is always shown beside the part.
- **Near-copies can be read differently.** Each document is read on its own, so the model can call one sentence support and a similar one in another document related. Lumen does not correct this, because copying a label from one passage to another could invent support. Counts of support can therefore be too low.
- **A denial can be set against the wrong thing.** When one text is a denial and the other gives another speaker's account, the rules report no contradiction. They can miss that there is another speaker, for example in "Y was confirmed by a court".
- **Disagreement is flagged, not resolved.** When the checkers read a passage in opposite ways, the claim shows `conflicting`, and the briefing widens its band.
- **Reported speech counts as a passage.** "The owner said the mine is safe" can support "The mine is safe". The source type and quote are shown so you can judge it.
- **Long sentences are skipped.** Sentences over 60 words or 360 characters are not compared, with or without a model. The model sees only the three closest sentences per claim and document, or up to 16 that share a key word when fewer than three are close. Text without spaces, such as Chinese or Japanese, is often too long to quote because it is not split into sentences.
- **Units are converted only for common measures.** Length, area, volume, weight, speed, time and temperature are compared across units with a 3% margin (1 °C for temperature). Currencies are never converted, and tons, gallons and a bare "m" are not recognized as units.
- **Source types are inferred.** They come from addresses, credits and wording. For pasted text the user typed those details, so a pasted "court filing" is not proof of one.
- **Stream counts inherit the coverage check's errors.** A reprint that the coverage rules miss, such as a paraphrase, still counts as a separate stream.
- **A rebuttal can be left out of the count.** An article that cites or links to the one being checked can be grouped with it. Its passages are listed, but they count for neither side and do not affect the overall stance.
- **Prior fact-checks are matched by word overlap.** A match may concern a slightly different claim. They come from a file on this machine that you choose, and Lumen does not check it.
- **Text may leave your machine.** Unless `deterministic_only` is set or a local model is used, claims and selected sentences go to the model provider.

### Scored briefing on real articles (`POST /documents/{id}/analyze`, `GET /documents/{id}/briefing`)

- **A band is not a probability.** It shows what fixed rules found in the documents compared. The points, caps and widths are judgment calls and have not been calibrated against real news.
- **It is only as good as the earlier stages.** A missed claim, a misread passage or an undetected reprint carries through to the band. Every band shows its quotes and rules so you can check them.
- **Low does not mean false.** A true claim with no related documents added stays `unchecked` or `unknown`.
- **Every supporting stream counts the same.** A careful local report and a careless one add the same points. Only primary documents get extra weight, and that label is inferred.
- **The primary-document label can be wrong.** Pasted text that looks like a court filing earns the extra points.
- **Unnamed sources and missing comparison bases come from English word rules,** so a cap can be missed or applied wrongly.
- **"Not present in other streams" can be wrong.** It is decided by shared words, so a paraphrase can be missed. A stream about a different event also counts as not mentioning the claim.
- **An omission signal says nothing about motive.** It covers this article's claims that others do not mention. The reverse is described in the next section.
- **Emphasis is approximate.** "Headline" is the stored title and "lede" is the first paragraph of the extracted text.
- **Reading a briefing leaves no trace.** Only `POST /documents/{id}/analyze` stores a briefing and records it in the ledger. A briefing read after a stage changes, but before the next analysis, is not on the record.
- **Related passages are a sample.** A claim card lists at most five passages that did not settle the claim, and gives the total of differently worded ones. The model or the rules may have misjudged them, so read them.
- **A cautious second checker can hold back real support.** If the fixed-rule checker wrongly reads a supporting passage as contradicting, that stream earns no points. The band's upper end still allows for it, and both readings are shown.
- **Claims about the future show no band,** even when the checkers disagree about a passage. The disagreement is stated in words.
- **The coverage grid needs every stored text.** If one is missing or damaged, the briefing is returned without the grid and says so.
- **Without a working model provider, an analysis can reuse a run made by a different model.** This happens only if you did not name a model. The briefing says which model was used.

### Details in other reports that this article does not mention (`unmentioned_details` in the briefing)

- **It says nothing about why a detail is missing.** An article can leave things out for space, timing or focus, and another report may have been published later.
- **A listed detail may be in the article after all.** Fixed rules and a model look for it, but both can miss a paraphrase. Check the article before relying on the list.
- **A few repeats are dropped with something new in them.** If the article already reports a denial, another report's sentence with the same denial is dropped even if it names one more group. A sentence that mostly repeats the article but adds a small detail can still be listed.
- **A sentence can mix old and new.** The whole sentence is quoted, so part of it may repeat what the article says. Lumen names the words it found to be new. A model chose them and judged that the fact is missing. Code checked that they are in a quoted sentence and that the article lacks at least one key word or figure of them. A small addition to a fact the article states is dropped only if the model marks it as one, and it often does not.
- **The details are not checked.** They are other outlets' own words, which can be wrong or one-sided. They affect no status or band.
- **It is not a full list.** At most 36 sentences are compared, 12 per independent source, and at most six details are shown. Sentences over 50 words or 360 characters, questions, quoted speech that does not name its speaker, and opening sentences that retell the event are skipped. A detail found only there is missed.
- **Reports that do not clearly share names or wording with the article are skipped,** even if you added them yourself.
- **"Independent sources" can be too low or too high.** Nearly identical sentences count once, and sentences that share no new word are not counted together. Outlets that each report the same company or government statement count separately, as do outlets that rely on one unnamed origin.
- **Long articles are shown to the model in part.** Above 20,000 characters it reads only the sentences closest to the other reports. Fixed rules still read all of it. The model is told its text is partial, and the section says so next to the details, but a detail stated only in the unseen part can still be listed. The same holds if sentences of the article are withheld because they read like instructions.
- **Directions to a model are caught only in fixed English wordings.** A direction in the middle of a sentence, or in words the rules do not know, could sway which sentences are picked. In rare cases an ordinary sentence worded that way is left out.
- **The word rules are for English.** In other languages the list is less reliable.
- **It needs a model.** With `deterministic_only`, or when the step fails, the briefing says the comparison was not made.
- **Accuracy is not measured.** It has been read by hand on a few live articles, which is too few for an error rate.

### History and context (`background` in the briefing)

- **Wikipedia is the only source.** Volunteers write it. Anyone can edit it, including people involved in the story, and it can be wrong, one-sided or out of date. Lumen shows when the page was last edited, but does not check what it says.
- **A page can be the wrong one.** Fixed rules match it to the article by shared words. Someone with the same name, job and country could still pass. One case needs less shared wording: a company the article often names and describes with the same nationality and trade as the page. The page must have exactly the title that was asked for.
- **Good pages can be missed.** The rules drop a page when they are not sure, so an important person or side may have no background. This includes people the article never gives a full name, and subjects without a proper name, such as a farm bill. A short text, such as a screenshot, often shares too few words with any page. The model that names topics can also give a different list each time. At most four topics are shown.
- **The choice of topics can tilt the picture.** A model proposes them. It is told to cover the different sides, but no rule checks that it did.
- **The count of government sites is approximate.** It goes by web address and a short fixed list of state news agencies and broadcasters. It covers all links to outside sites, not only references. Library sites, Wikipedia's own sites and archive links that hide the original address are left out of both the count and the total, so the total can be much smaller than the number of links on the page. Libraries are recognized from a fixed list and a few common words in the address, so some may still be counted. It misses state-linked companies, parties and sites not on the list.
- **Publicly funded outlets with their own editors are not counted,** such as the BBC, DW, RFE/RL and Al Jazeera. Voice of America is counted as a United States government site. These are judgment calls, and the list is in `apps/api/app/government_sites.py`.
- **A low count does not mean a balanced page.** News reports that repeat a government's statement are not counted, and neither are a party's own non-government sites.
- **Text is shortened.** Lumen shows the start of the page's introduction and up to three history passages picked by the words they share with the article, favouring later years. An event that matters can be left out, a shared word can be a coincidence, and a passage read alone can lose its context. The pick follows the article's own wording, so it can follow the article's framing. Sentences that read like instructions to a model are left out and counted.
- **English only,** both for the pages and for the word rules.
- **It needs a model and the coverage search.** Without either, `background` is null unless an earlier lookup is stored. A finished lookup is reused for 24 hours. If a later attempt fails, the briefing says so instead of showing the earlier one. Turning search off stops new lookups but still shows a stored one.
- **Accuracy is not measured.** It has been read by hand on a few live articles, which is too few for an error rate.

### Framing analysis on real articles (`POST /documents/{id}/framing`)

- **It is analysis, not fact.** A listed device describes wording. It does not show that anything is untrue or that anyone meant to mislead. Persuasive wording is common in honest writing.
- **It never affects scores.** No claim status or band depends on it.
- **An empty list does not mean neutral wording.** The fixed rules know a short list of English phrases and six of the 26 techniques. The others need a model.
- **No error rate has been measured,** with or without a model. The rules were tested on synthetic sentences written by their author.
- **Fair wording can be flagged.** "Only two options" may be exactly right, and a strong word may be accurate. Some legal and technical uses, such as "reckless driving", are skipped, but not all.
- **Code checks the quote, not the judgment.** A model can quote a real passage and name the wrong technique.
- **Quoted speech is recognized by quotation marks and nearby reporting words or possessives.** In `London's "reckless" plan` the words are credited to London, even if they are the article's own. Marks used for irony near a word like "said" can be taken for speech. Reported speech without quotation marks is listed as the article's wording, with a note. When the speaker is unclear, no name is given.
- **Headline checks compare shared words.** They miss paraphrases and can be wrong about unusual units, fractions or figures written another way, such as "three to one" for 3-1. "Officials said" counts as an unnamed source, even for routine facts.
- **The headline is the stored title.** It can differ from what readers saw. Wording devices inside the headline itself are not listed.
- **Sides are recognized from a short list of party names,** mostly American and British, plus words such as "opponent" and names ending in "Party". Other parties are missed.
- **A restatement is an illustration.** Code checks its figures, names, order, negation, conditions, opposite words and vocabulary, not its whole meaning. It can miss two ordinary nouns that trade places ("the union sued the city"), or a dropped "Smith said". It also refuses many fair restatements.
- **Blocked words are a fixed list.** Disguised spellings are caught, but an accusation in other words, or with digits in place of letters, can pass.
- **A very short text can be quoted in full.** Quotes are capped, but a one-sentence post can fit inside the cap.
- **Text may leave your machine.** Unless `deterministic_only` is set or a local model is used, the article text goes to the model provider.

### Screenshots (`POST /ingest/screenshot`)

- **Lumen never says whether an image shows what it appears to show.** It lists signals read from the file, each with its own limitation.
- **The source is unverified.** A screenshot shows what the user captured. The interface around a post can be edited or cropped, and a file made to look ordinary will look ordinary here.
- **Missing Content Credentials (C2PA) mean nothing.** Most images have none. When a marker is found, its signature is not checked.
- **A visible handle is not an identity.** It is always labeled "handle shown in image: @X (unverified)".
- **Machine reading makes mistakes.** Without supplied words, Lumen reads the image with Tesseract, in English only. It can get letters, figures and punctuation wrong or miss a word, including a "not", and claims then quote the mistake exactly. In 11 made-up screenshots with 569 words, 5 words were wrong or missing, 3 of them in one small, dark, low-resolution picture. Those are clean pictures that were also used to adjust the rules, so expect worse on real ones. Photos of screens, handwriting, stylized logos and complex layouts were not tested.
- **Warnings about a reading are incomplete.** At most 20 doubtful words, 10 wide gaps and 60 left-out lines are listed, and the page does not say when a list was cut. Doubtful words and wide gaps are listed, but most of the mistakes above came without a doubtful-word warning.
- **Lines are left out by fixed rules.** Status bars, menus, counts, addresses, outlet names and side columns are removed from the text and listed. A rule can remove a line that mattered or keep one that did not.
- **The headline and outlet are guesses.** They come from text size, position and a short list of names, and they shape the search. A wrong guess can be corrected on the page.
- **Reading needs Tesseract on the machine that runs Lumen.** Without it, or if it fails, the image is stored without claims and the reason is shown.
- **Supplied words are not compared with the pixels.**
- **Two readings can share a mistake.** The comparison catches different wording, negations and handles, and figures that differ in value, sign, scale or unit or appear in only one reading. A bare number alone on a line is taken for an interface count, such as likes, so a model reading that drops one is not flagged. It can miss other small changes, such as one name in a long post, and can warn about harmless differences. The 0.70 threshold is a judgment call and has not been calibrated.
- **The picture type and missing context are guesses from the text.** The rules are English only and have no measured error rate. An empty list does not mean the image is complete.
- **The fingerprint may cover only the file's bytes.** Without Pillow the picture is not decoded, so a re-saved copy will not match.
- **Screenshots are never treated as primary documents,** even when they show one. This can understate good evidence.
- **Short text can appear in full.** Ingest and provenance responses shorten text only above 500 characters, so a short post or message is returned whole to anyone who can reach the API.
- **The original image is kept,** including any location or device details inside the file.

### The `/inspect` page

- **A result link is open to anyone who can open this Lumen.** The address holds the document ID, and there is no login.
- **Images are limited to 7 MB** on the page. The API accepts up to 10 MB.
- **Claims appear before the evidence does.** Until the analysis finishes, the list is incomplete.
- **The summary at the top is counts and short quoted examples, not a judgment.** It repeats any mistake in the briefing under it: a misread passage is counted as a report that differs. "None found" means no differing passage was found in the reports compared, not that they agree.
- **Closed rows leave things out.** A long claim is cut after two lines, and its confidence band, reasons and quotes show only when it is opened. Five claims show at first, with any other where reports differ or may differ. Claims that can be checked come before others, then those sharing more words with the headline. That is a word rule, so a claim that matters can start folded. Full limits and search notes are also closed at first.

### Same-treatment checks

- **They cover the fixed rules only.** `evals/symmetry/` uses synthetic cases and scripted claims, and calls no model. Whether a real model favors a side, follows a leading preamble or obeys an injected instruction is unmeasured there. A clean result is a regression check, not proof of no bias.

### Challenges (`POST /challenges`)

- **Labels are self-described.** Lumen has no accounts, so anyone who can reach the API can file a challenge as a publisher or resolve one.
- **Filing or resolving a challenge changes no result.** An accepted correction needs a separate, versioned change.
- **Entries are permanent.** There is no way to edit or remove one, including personal details entered by mistake.
- **The list is not paginated.** `GET /challenges` returns every matching entry in one response. Pagination and authentication are needed before public exposure.
- **Retries need a key.** Without an `idempotency_key`, a decision sent again after a different one counts as a new decision and takes effect.
- **"Public" means visible to anyone who can reach this API.** No hosted ledger exists yet.

### Controlled demo (v0.6)

- The home page shows one controlled, fixture-backed claim story with four tabs: Story, Evidence, Why uncertain, and Audit.
- No URL fetching, crawling, scraping, RSS polling, or network enrichment happens in the default demo path.
- No model calls happen in the default demo path.
- The demo has no screenshot input. No phone app, user accounts, or hosted service exists yet.
- Manual input is controlled local text only. Submitted text, source labels, `source_url`, and URL-looking strings are user assertions and metadata. They are not fetched, authenticated, archived, or verified.
- Manual input is a container of claims, not evidence that the claims are true.
- Fixture data and manual submissions do not reflect the complexity of live news.
- Legacy or internal components may exist in the repository; they are not current product promises.

### Demo disclosures

These apply to the controlled demo, not to the real-article path. Every demo flow, API sample response, and UI path must show or link this file close to the output it qualifies. Demos must state that:

- the output comes from a controlled fixture or controlled manual input;
- no live sources, URLs, or external data were fetched;
- confidence bands describe the documented method applied to the available inputs, not a verdict on reality;
- audit references explain how an output was produced; they do not prove the claim.

## Part B — Will apply once the rest of the pipeline ships

### Evidence-checker error in confidence bands

Deciding whether a piece of evidence supports or contradicts a claim is hard. On hard public benchmarks, the best available automated checkers are wrong roughly one time in four. Lumen's checkers will make errors of this kind. Lumen will publish its own measured error rates for each pipeline stage, and will widen the displayed confidence when its checkers disagree with each other. Treat every evidence link as something to inspect, not a settled finding.

### Incomplete coverage of blocked and paywalled sites

Lumen does not bypass paywalls, logins, or bot blocking. Sites that block automated access or sit behind a paywall will be missing or only partly covered, both as inputs and as evidence. Evidence that exists only on such sites may not be found, so "no evidence found" can mean "evidence not reachable".

### Screenshot inputs

Screenshots can already be added, on `/inspect` or through the API, and their words are read on the machine that runs Lumen; see Part A. Still to come are other languages and a dedicated search for the published original.

### Hosted-budget caps

A hosted Lumen service may pay for model calls from a capped, publicly disclosed budget. When the budget is used up, the hosted service may slow down, queue requests, analyze less, or pause model-assisted steps until the budget resets. Users can supply their own key or self-host with a local model. Funding never changes results: the same inputs and rules give the same confidence and status whoever pays.

### Local model quality

Lumen must run without any paid key, using a local model. Smaller local models may extract claims and match evidence less accurately than larger hosted ones. Results will record which model was used so the difference can be inspected.

## Applies in both

### Analytical limits

Lumen may fail or underperform when:

- source coverage is incomplete;
- primary evidence is missing;
- source metadata is unavailable;
- claims are ambiguous or nested;
- translation is required;
- images or video lack provenance;
- timestamps are unclear;
- adversaries seed coordinated narratives;
- sources cite each other circularly;
- anonymous claims are laundered through multiple outlets;
- events change after the analysis is run;
- evidence is forged, selective, or taken out of context.

### Confidence limits

Confidence bands are method explanations, not instructions to believe.

A high band means the published rules found stronger support in the available inputs. It does not remove uncertainty.

A low or unknown band does not mean a claim is false. It means Lumen lacks adequate support under its rules.

### Source-independence limits

Source-dependency detection is limited. It may miss shared ownership, undisclosed funding, copied reporting, syndicated material, or a common anonymous origin. When independence is unclear, Lumen should say so rather than raise confidence.

### Audit limits

Audit logs are tamper-evident, not tamper-proof. Hash-chain verification can detect inconsistent changes but cannot prevent deletion, replacement, or full regeneration by someone with filesystem access.

## User responsibility

Inspect the sources, quotes, limitations, uncertainty notes, audit references, and confidence reasons. Lumen is built to support judgment, not replace it.

You can challenge a limitation, a confidence reason, audit completeness, or interface wording through `ADVERSARIAL_REVIEW.md`.
