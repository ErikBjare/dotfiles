import { Action, ActionPanel, Color, Icon, List, closeMainWindow, getPreferenceValues, showToast, Toast } from "@raycast/api";
import { useExec } from "@raycast/utils";
import { execFile } from "node:child_process";
import { homedir } from "node:os";

// One entry of `vtabs.py SOCKET sessions --json --all` (home/.tmux/vtabs.py).
type Entry = {
  kind: "agent" | "window";
  target: string;
  pane: string;
  host: string;
  where: string;
  title: string;
  harness: string;
  state: string;
  age: string;
  path: string;
  repo: string;
  session_id: string;
  refs: { ref: string; acted: boolean; when: number }[];
  keywords: string[];
};

const STATE_COLOR: Record<string, Color> = {
  working: Color.Blue,
  asks: Color.Purple,
  done: Color.Green,
  blocked: Color.Red,
  error: Color.Red,
  waiting: Color.Yellow,
  seen: Color.SecondaryText,
  idle: Color.SecondaryText,
};

function helper(): string {
  const { helper } = getPreferenceValues<{ helper?: string }>();
  return (helper || "~/.tmux/vtabs-sessions.sh").replace(/^~(?=\/)/, homedir());
}

function refUrl(ref: string): string {
  // github.com redirects issues/N to pull/N for a pull request.
  const [repo, number] = ref.split("#");
  return `https://github.com/${repo}/issues/${number}`;
}

async function jump(e: Entry) {
  await closeMainWindow();
  execFile(helper(), ["jump", e.target, e.pane], (error, stdout) => {
    if (error) {
      showToast({ style: Toast.Style.Failure, title: "Could not jump", message: stdout.trim() || error.message });
    }
  });
}

function Item({ e }: { e: Entry }) {
  const acted = e.refs.filter((r) => r.acted);
  const accessories: List.Item.Accessory[] = [];
  if (acted.length) accessories.push({ text: acted[0].ref.split("/")[1], tooltip: acted.map((r) => r.ref).join("\n") });
  if (e.state) accessories.push({ tag: { value: e.state, color: STATE_COLOR[e.state] ?? Color.SecondaryText } });
  if (e.age) accessories.push({ text: e.age });
  const keywords = [e.where, e.repo, e.path, e.host, e.harness, ...e.keywords, ...e.refs.map((r) => r.ref)].filter(Boolean);
  return (
    <List.Item
      title={e.title}
      subtitle={`${e.where}${e.harness ? ` · ${e.harness}` : ""}`}
      icon={e.kind === "agent" ? Icon.Stars : Icon.Terminal}
      keywords={keywords}
      accessories={accessories}
      actions={
        <ActionPanel>
          <Action title="Jump to Session" icon={Icon.ArrowRight} onAction={() => jump(e)} />
          {acted.slice(0, 5).map((r) => (
            <Action.OpenInBrowser key={r.ref} title={`Open ${r.ref}`} url={refUrl(r.ref)} />
          ))}
          {e.session_id ? <Action.CopyToClipboard title="Copy Session ID" content={e.session_id} /> : null}
          <Action.CopyToClipboard title="Copy Location" content={e.where} />
          {e.path ? <Action.CopyToClipboard title="Copy Directory" content={e.path} /> : null}
        </ActionPanel>
      }
    />
  );
}

export default function Command() {
  const { data, isLoading, error } = useExec(helper(), ["sessions", "--json", "--all"], {
    parseOutput: ({ stdout }) => JSON.parse(stdout || "[]") as Entry[],
    keepPreviousData: true,
  });
  const entries = data ?? [];
  return (
    <List isLoading={isLoading} searchBarPlaceholder="Search agent sessions and tmux windows…">
      {error ? <List.EmptyView title="Could not list sessions" description={String(error.message)} /> : null}
      <List.Section title="Agent sessions">
        {entries.filter((e) => e.kind === "agent").map((e) => (
          <Item key={`${e.target}|${e.pane}`} e={e} />
        ))}
      </List.Section>
      <List.Section title="tmux windows">
        {entries.filter((e) => e.kind === "window").map((e) => (
          <Item key={`${e.target}|${e.pane}`} e={e} />
        ))}
      </List.Section>
    </List>
  );
}
