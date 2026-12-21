const form = document.querySelector("#search-form");
const queryInput = document.querySelector("#query");
const asOfInput = document.querySelector("#as-of");
const placeInput = document.querySelector("#place");
const submitButton = document.querySelector("#submit");
const statusMessage = document.querySelector("#status");
const resultCount = document.querySelector("#result-count");
const resultsContainer = document.querySelector("#results");
const answerPanel = document.querySelector("#answer-panel");

function addTextElement(parent, tag, className, value) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  element.textContent = value;
  parent.append(element);
  return element;
}

function formatLevel(level) {
  return { federal: "Federal", state: "State", municipal: "Municipal" }[level] || level;
}

function appendResult(result, index) {
  const article = document.createElement("article");
  article.className = "result-card";

  const top = document.createElement("div");
  top.className = "card-top";
  const law = document.createElement("div");
  law.className = "law-ident";
  addTextElement(law, "span", "law-name", result.law_name);
  addTextElement(law, "span", "law-level", formatLevel(result.level));
  top.append(law);
  addTextElement(top, "span", "rank", `#${index + 1}`);
  article.append(top);

  addTextElement(article, "h3", "provision-title", result.citation);
  addTextElement(
    article,
    "p",
    "provision-id",
    `Parent provision: ${result.provision_id}${result.title ? ` · ${result.title}` : ""}`,
  );
  if (result.citation_fallback) {
    addTextElement(article, "p", "citation-fallback", result.citation_fallback);
  }
  if (result.originating_hit) {
    addTextElement(
      article,
      "p",
      "graph-origin",
      `Linked from ${result.originating_hit} via ${result.edge_type}`,
    );
  }

  const details = document.createElement("div");
  details.className = "version-details";
  addTextElement(details, "span", "", `Version: ${result.version_id}`);
  addTextElement(
    details,
    "span",
    "",
    `Valid: ${result.valid_from} to ${result.valid_to || "open"}`,
  );
  article.append(details);

  const passage = document.createElement("p");
  passage.className = "passage";
  passage.textContent = result.text;
  article.append(passage);

  const parent = document.createElement("details");
  parent.className = "parent-provision";
  addTextElement(parent, "summary", "", "Open full parent provision");
  const parentText = document.createElement("p");
  parentText.textContent = result.parent_text;
  parent.append(parentText);
  article.append(parent);

  const footer = document.createElement("div");
  footer.className = "card-footer";
  if (result.source_url) {
    try {
      const source = new URL(result.source_url);
      if (source.protocol === "https:" || source.protocol === "http:") {
        const link = document.createElement("a");
        link.href = source.href;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = "Open source ↗";
        footer.append(link);
      } else {
        addTextElement(footer, "span", "source-unavailable", "Source link unavailable");
      }
    } catch {
      addTextElement(footer, "span", "source-unavailable", "Source URL unavailable");
    }
  }
  article.append(footer);
  resultsContainer.append(article);
}

function showAnswer(data) {
  answerPanel.replaceChildren();
  answerPanel.hidden = true;
  if (!data.answer && !data.answer_notice) return;

  answerPanel.hidden = false;
  addTextElement(answerPanel, "h3", "", "Answer");
  if (data.answer) addTextElement(answerPanel, "p", "answer-text", data.answer);
  for (const condition of data.conditions || []) {
    addTextElement(answerPanel, "p", "answer-condition", condition);
  }
  if (data.answer_notice) {
    addTextElement(answerPanel, "p", "answer-notice", data.answer_notice);
  }
  for (const citation of data.citations || []) {
    const item = document.createElement("blockquote");
    addTextElement(item, "strong", "", citation.provision);
    addTextElement(item, "p", "", `“${citation.quote}”`);
    if (citation.source_url) {
      try {
        const source = new URL(citation.source_url);
        if (source.protocol === "https:" || source.protocol === "http:") {
          const link = document.createElement("a");
          link.href = source.href;
          link.target = "_blank";
          link.rel = "noopener noreferrer";
          link.textContent = "Source";
          item.append(link);
        }
      } catch {
        addTextElement(item, "span", "source-unavailable", "Source URL unavailable");
      }
    }
    answerPanel.append(item);
  }
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  resultsContainer.replaceChildren();
  answerPanel.replaceChildren();
  answerPanel.hidden = true;
  resultCount.textContent = "";
  statusMessage.hidden = false;
  statusMessage.textContent = "Retrieving passages and checking the answer…";
  statusMessage.className = "status is-loading";
  submitButton.disabled = true;

  const payload = {
    query: queryInput.value,
    as_of: asOfInput.value || null,
    place: placeInput.value.trim() || null,
  };

  try {
    const response = await fetch("/api/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await response.json();
    if (!response.ok) {
      throw new Error(data.error?.message || `Search failed (${response.status})`);
    }

    showAnswer(data);
    data.results.forEach(appendResult);
    resultCount.textContent = `${data.results.length} passages`;
    const source = {
      provided: "selected",
      question: "from question",
      today: "today (no date specified)",
      ambiguous_year: "today (year-only date ignored)",
    }[data.as_of_source] || data.as_of_source;
    const dateLine = `Effective date: ${data.effective_as_of} (${source})`;
    const placeLine = data.place ? ` · Place scope: ${data.place} and parent jurisdictions` : "";
    const eventLine = data.event_period
      ? ` · Event date: ${data.event_period.start} to ${data.event_period.end}`
      : "";
    const stateMessage = data.state === "no_relevant_passage"
      ? "No relevant passage found."
      : "";
    statusMessage.textContent = [dateLine + placeLine + eventLine, data.notice, stateMessage]
      .filter(Boolean)
      .join(" ");
    statusMessage.hidden = false;
    statusMessage.className = data.notice ? "status is-warning" : "status";
  } catch (error) {
    statusMessage.hidden = false;
    statusMessage.textContent = error.message;
    statusMessage.className = "status is-error";
  } finally {
    submitButton.disabled = false;
  }
});
