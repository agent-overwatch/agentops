// AgentOps plugin for OpenCode, installed by setup_opencode.py. It does two things: tells the board when a permission
// request is waiting, and tells workers which session started them.
import { appendFileSync, mkdirSync } from "node:fs"
import { homedir } from "node:os"
import { join } from "node:path"

const dir = join(homedir(), ".agentops")

export const AgentOps = async () => ({
  event: async ({ event }) => {
    if (event.type !== "permission.asked" && event.type !== "permission.replied") return
    try {
      mkdirSync(dir, { recursive: true })
      const line = { session: event.properties.sessionID, waiting: event.type === "permission.asked" }
      appendFileSync(join(dir, "opencode-waiting.jsonl"), JSON.stringify(line) + "\n")
    } catch {}      // the board is optional: never get in OpenCode's way
  },
  "shell.env": async (input, output) => {
    if (input.sessionID) output.env.AGENTOPS_SESSION_ID = input.sessionID
  },
})
