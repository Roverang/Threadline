"use client";

import { Fragment, useId, useState, type FormEvent } from "react";
import { openDocument } from "@/lib/open-document";
import { api, errorMessage, useDemo } from "@/lib/session";

type Citation = {
  document_id: string;
  filename: string;
  page: number | null;
  quote: string;
  excerpt: string;
};

type Answer = {
  statements: { text: string; citations: number[] }[];
  citations: Citation[];
  omitted: number;
};

type Turn = { id: number; question: string; answer?: Answer; error?: string };

const HISTORY = 5;
const EXAMPLES = [
  "How many vacation days do employees get, and do they carry over?",
  "What should I do first if checkout is down?",
  "What is the parental leave policy?",
];
const answerText = (answer: Answer) => answer.statements.map(({ text }) => text).join(" ");

export function Ask({ path }: { path: string }) {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const demo = useDemo();

  async function ask(question: string, earlier: Turn[]) {
    const id = (earlier.at(-1)?.id ?? 0) + 1;
    setTurns([...earlier, { id, question }]);
    setBusy(true);
    let result: Partial<Turn>;
    try {
      const history = earlier
        .flatMap((turn) =>
          turn.answer ? [{ question: turn.question, answer: answerText(turn.answer) }] : [],
        )
        .slice(-HISTORY);
      result = {
        answer: await api<Answer>(`${path}/answers`, {
          method: "POST",
          body: JSON.stringify({ question, history }),
        }),
      };
    } catch (cause) {
      result = { error: errorMessage(cause) };
    }
    setTurns((all) => all.map((turn) => (turn.id === id ? { ...turn, ...result } : turn)));
    setBusy(false);
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    const question = draft.trim();
    if (!question || busy) return;
    setDraft("");
    void ask(question, turns);
  }

  return (
    <section className="grid gap-6" aria-label="Ask">
      {turns.length > 0 && (
        <ol className="grid gap-8" aria-live="polite">
          {turns.map((turn, index) => (
            <li key={turn.id} className="grid gap-3">
              <h2 className="min-w-0 break-words font-semibold">{turn.question}</h2>
              {turn.answer && <AnswerView answer={turn.answer} path={path} />}
              {turn.error && (
                <div role="alert" className="grid justify-items-start gap-2">
                  <p className="text-danger">{turn.error}</p>
                  {index === turns.length - 1 && (
                    <button
                      className="link"
                      onClick={() => void ask(turn.question, turns.slice(0, -1))}
                    >
                      Try again
                    </button>
                  )}
                </div>
              )}
              {!turn.answer && !turn.error && (
                <p role="status" className="text-muted">
                  Reading your documents…
                </p>
              )}
            </li>
          ))}
        </ol>
      )}

      {demo && turns.length === 0 && (
        <ul className="grid gap-2" aria-label="Example questions">
          {EXAMPLES.map((example) => (
            <li key={example}>
              <button className="link text-left" onClick={() => void ask(example, [])}>
                {example}
              </button>
            </li>
          ))}
        </ul>
      )}

      <form onSubmit={submit} className="flex flex-wrap items-end gap-3">
        <label className="grid min-w-48 flex-1 gap-1">
          {turns.length > 0 ? "Ask a follow-up" : "Ask about this workspace’s documents"}
          <input
            className="input"
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            maxLength={500}
            required
          />
        </label>
        <button className="button" disabled={busy}>
          {busy ? "Answering…" : "Ask"}
        </button>
      </form>
      <p className="-mt-3 text-sm text-muted">
        Answers are written by AI from your documents and can be wrong, so check the sources.
        Conversations aren’t saved.{" "}
        {turns.length > 0 && !busy && (
          <button className="link" onClick={() => setTurns([])}>
            Start over
          </button>
        )}
      </p>
    </section>
  );
}

function AnswerView({ answer, path }: { answer: Answer; path: string }) {
  const [error, setError] = useState<string | null>(null);
  const prefix = useId();

  function open(citation: Citation) {
    setError(null);
    openDocument(path, citation).catch((cause) => setError(errorMessage(cause)));
  }

  if (answer.statements.length === 0) {
    return (
      <p>
        {answer.omitted > 0
          ? "I couldn’t confirm an answer against your documents, so I’m not showing one."
          : "The documents in this workspace don’t contain enough to answer that."}
      </p>
    );
  }

  return (
    <>
      <p className="min-w-0 break-words">
        {answer.statements.map((statement, index) => (
          <Fragment key={index}>
            {statement.text}
            {statement.citations.map((number) => (
              <a
                key={number}
                className="link ml-1 text-sm"
                href={`#${prefix}${number}`}
                aria-label={`Source ${number}`}
              >
                [{number}]
              </a>
            ))}{" "}
          </Fragment>
        ))}
      </p>
      {answer.omitted > 0 && (
        <p className="text-sm text-muted">
          Part of the answer was left out because its source couldn’t be confirmed.
        </p>
      )}
      <ol className="thread grid gap-4" aria-label="Sources">
        {answer.citations.map((citation, index) => (
          <li key={index} id={`${prefix}${index + 1}`} className="grid scroll-mt-6 gap-1 text-sm">
            <span className="min-w-0">
              [{index + 1}]{" "}
              <button
                className="link max-w-full break-words text-left font-medium"
                onClick={() => open(citation)}
              >
                {citation.filename}
                {citation.page !== null && `, page ${citation.page}`}
              </button>
            </span>
            <Excerpt {...citation} />
          </li>
        ))}
      </ol>
      {error && (
        <p role="alert" className="text-danger">
          {error}
        </p>
      )}
    </>
  );
}

function Excerpt({ excerpt, quote }: Citation) {
  const at = excerpt.indexOf(quote);
  if (at === -1) return <p className="min-w-0 break-words text-muted">{excerpt}</p>;
  return (
    <p className="min-w-0 break-words text-muted">
      {excerpt.slice(0, at)}
      <mark className="bg-transparent font-medium text-foreground">{quote}</mark>
      {excerpt.slice(at + quote.length)}
    </p>
  );
}
