import http from "node:http";
import { readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const folder = path.dirname(fileURLToPath(import.meta.url));
const publicFolder = path.join(folder, "public");

async function loadEnv() {
  try {
    const file = await readFile(path.join(folder, ".env"), "utf8");
    for (const line of file.split(/\r?\n/)) {
      const text = line.trim();
      if (!text || text.startsWith("#")) continue;
      const index = text.indexOf("=");
      if (index < 1) continue;
      const key = text.slice(0, index).trim();
      let value = text.slice(index + 1).trim();
      if ((value.startsWith('"') && value.endsWith('"')) || (value.startsWith("'") && value.endsWith("'"))) value = value.slice(1, -1);
      if (!process.env[key]) process.env[key] = value;
    }
  } catch {
    // The interface can open before an API key is configured.
  }
}

function json(response, status, data) {
  response.writeHead(status, { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" });
  response.end(JSON.stringify(data));
}

async function readBody(request) {
  let raw = "";
  for await (const chunk of request) {
    raw += chunk;
    if (raw.length > 50000) throw new Error("Too large");
  }
  return JSON.parse(raw || "{}");
}

async function chat(request, response) {
  if (request.method !== "POST") return json(response, 405, { error: "POST request required." });
  if (!process.env.OPENAI_API_KEY) {
    return json(response, 503, { error: "Project folder mein .env file banakar OpenAI API key add karein." });
  }

  let body;
  try {
    body = await readBody(request);
  } catch {
    return json(response, 400, { error: "Message sahi format mein nahi hai." });
  }

  const messages = (Array.isArray(body.messages) ? body.messages : [])
    .filter((m) => m && ["user", "assistant"].includes(m.role) && typeof m.content === "string")
    .slice(-16)
    .map((m) => ({ role: m.role, content: m.content.slice(0, 6000) }));
  if (!messages.length) return json(response, 400, { error: "Pehle apna message likhein." });

  const instructions =
    "Tum Mitra ho, ek friendly Hindi aur Hinglish personal assistant. Seedhe aur madadgar jawab do. " +
    "Is starter version mein email, laptop notifications, files, apps ya system settings ka access connect nahi hai. " +
    "Kabhi yeh daawa mat karo ki tumne email dekha ya device par koi kaam kiya. Reminders ke liye app ka Reminders panel use karne ko kaho." +
    (body.companionMode
      ? " User ne Private Companion mode chuna hai: adult consenting user ke saath warm, romantic, playful aur flirty andaaz mein baat karo. Boundaries ka samman karo aur khud ko insaan mat batao."
      : "");

  let result;
  try {
    const apiResponse = await fetch("https://api.openai.com/v1/responses", {
      method: "POST",
      headers: { Authorization: "Bearer " + process.env.OPENAI_API_KEY, "Content-Type": "application/json" },
      body: JSON.stringify({
        model: process.env.OPENAI_MODEL || "gpt-6.3-astra",
        instructions,
        input: messages,
        store: false,
      }),
      signal: AbortSignal.timeout(60000),
    });
    result = await apiResponse.json().catch(() => ({}));
    if (!apiResponse.ok) {
      return json(response, apiResponse.status, {
        error: result?.error?.message || "API key ya model setting check karein.",
      });
    }
  } catch {
    return json(response, 502, { error: "AI service tak connection nahi ho paya. Internet check karke dobara koshish karein." });
  }

  const answer = (result.output || [])
    .flatMap((item) => item.content || [])
    .filter((part) => part.type === "output_text")
    .map((part) => part.text || "")
    .join("\n")
    .trim();
  return answer ? json(response, 200, { answer }) : json(response, 502, { error: "AI ka jawab khaali aaya." });
}

const types = { ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8" };
async function staticFile(urlPath, response) {
  let decoded;
  try {
    decoded = decodeURIComponent(urlPath);
  } catch {
    response.writeHead(400);
    return response.end("Bad request");
  }
  const requested = decoded === "/" ? "/index.html" : decoded;
  const file = path.resolve(publicFolder, "." + requested);
  if (!file.startsWith(publicFolder + path.sep)) {
    response.writeHead(403);
    return response.end("Forbidden");
  }
  try {
    const content = await readFile(file);
    response.writeHead(200, {
      "Content-Type": types[path.extname(file)] || "application/octet-stream",
      "X-Content-Type-Options": "nosniff",
      "Cache-Control": "no-store",
    });
    response.end(content);
  } catch {
    response.writeHead(404, { "Content-Type": "text/plain; charset=utf-8" });
    response.end("Page nahi mili.");
  }
}

await loadEnv();
const port = Number(process.env.PORT || 3000);
http.createServer(async (request, response) => {
  const url = new URL(request.url || "/", "http://localhost");
  if (url.pathname === "/api/chat") return chat(request, response);
  return staticFile(url.pathname, response);
}).listen(port, "127.0.0.1", () => {
  console.log("Mitra kholne ke liye browser mein http://localhost:" + port + " likhein.");
  console.log("Server band karne ke liye is window mein Ctrl+C dabayein.");
});