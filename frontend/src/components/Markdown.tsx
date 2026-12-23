import { Children, Fragment, type ReactNode } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkBreaks from "remark-breaks";
import remarkGfm from "remark-gfm";

import { cn } from "@/lib/utils";

// 把文本里的 [1] 标成小徽标，对应答案下方的引用块
function withCitations(children: ReactNode): ReactNode {
  return Children.map(children, (child) => {
    if (typeof child !== "string") return child;
    return child.split(/(\[\d+\])/).map((part, i) =>
      /^\[\d+\]$/.test(part) ? (
        <sup key={i} className="mx-0.5 font-medium text-primary">
          {part}
        </sup>
      ) : (
        <Fragment key={i}>{part}</Fragment>
      ),
    );
  });
}

const components: Components = {
  p: ({ children }) => <p>{withCitations(children)}</p>,
  li: ({ children }) => <li>{withCitations(children)}</li>,
  strong: ({ children }) => (
    <strong className="font-semibold">{withCitations(children)}</strong>
  ),
  em: ({ children }) => <em>{withCitations(children)}</em>,
  h1: ({ children }) => (
    <h1 className="text-lg font-semibold">{withCitations(children)}</h1>
  ),
  h2: ({ children }) => (
    <h2 className="text-base font-semibold">{withCitations(children)}</h2>
  ),
  h3: ({ children }) => (
    <h3 className="font-semibold">{withCitations(children)}</h3>
  ),
  h4: ({ children }) => (
    <h4 className="font-semibold">{withCitations(children)}</h4>
  ),
  ul: ({ children }) => <ul className="list-disc pl-5">{children}</ul>,
  ol: ({ children }) => <ol className="list-decimal pl-5">{children}</ol>,
  blockquote: ({ children }) => (
    <blockquote className="border-l-2 pl-3 text-muted-foreground">
      {children}
    </blockquote>
  ),
  hr: () => <hr className="border-border" />,
  a: ({ children, href }) => (
    <a
      href={href}
      target="_blank"
      rel="noreferrer"
      className="text-primary underline underline-offset-2"
    >
      {children}
    </a>
  ),
  // 行内代码与代码块：代码块的 <code> 在 <pre> 内，由 pre 负责背景
  code: ({ children, className }) => (
    <code
      className={cn(
        "rounded bg-muted px-1 py-0.5 font-mono text-[0.85em] [pre_&]:bg-transparent [pre_&]:p-0",
        className,
      )}
    >
      {children}
    </code>
  ),
  pre: ({ children }) => (
    <pre className="overflow-x-auto rounded-lg bg-muted p-3 font-mono text-xs leading-relaxed">
      {children}
    </pre>
  ),
  table: ({ children }) => (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse text-left">{children}</table>
    </div>
  ),
  th: ({ children }) => (
    <th className="border-b px-2 py-1.5 font-medium">
      {withCitations(children)}
    </th>
  ),
  td: ({ children }) => (
    <td className="border-b px-2 py-1.5">{withCitations(children)}</td>
  ),
};

// 助手回答的 markdown 渲染（GFM）。react-markdown 默认不渲染原始 HTML，无需额外净化。
export default function Markdown({ children }: { children: string }) {
  return (
    <div className="flex flex-col gap-3 text-sm leading-relaxed break-words">
      <ReactMarkdown remarkPlugins={[remarkGfm, remarkBreaks]} components={components}>
        {children}
      </ReactMarkdown>
    </div>
  );
}
