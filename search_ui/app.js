const form = document.querySelector("#search-form");
const queryInput = document.querySelector("#query");
const submitButton = document.querySelector("#submit");
const statusMessage = document.querySelector("#status");
const resultCount = document.querySelector("#result-count");
const resultsContainer = document.querySelector("#results");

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

  addTextElement(article, "h3", "provision-title", result.title || result.provision_id);
  addTextElement(article, "p", "provision-id", result.provision_id);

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

  const footer = document.createElement("div");
  footer.className = "card-footer";
  addTextElement(footer, "span", "score", `Hybrid score ${Number(result.rank).toFixed(5)}`);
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

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  resultsContainer.replaceChildren();
  resultCount.textContent = "";
  statusMessage.hidden = false;
  statusMessage.textContent = "Searching BM25 and dense indexes…";
  statusMessage.className = "status is-loading";
  submitButton.disabled = true;

  const payload = {
    query: queryInput.value,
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

    data.results.forEach(appendResult);
    resultCount.textContent = `${data.results.length} passages`;
    statusMessage.hidden = data.results.length > 0;
    statusMessage.textContent = data.results.length
      ? ""
      : "No matching passages for this question.";
    statusMessage.className = "status";
  } catch (error) {
    statusMessage.hidden = false;
    statusMessage.textContent = error.message;
    statusMessage.className = "status is-error";
  } finally {
    submitButton.disabled = false;
  }
});
