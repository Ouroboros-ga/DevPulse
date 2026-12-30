// Controlled direct Node entry. The parent closes stdin to release this exact server.
const net = require("node:net");
const crypto = require("node:crypto");
const readline = require("node:readline");
const token = crypto.randomBytes(12).toString("hex");
const write = value => console.log(JSON.stringify(value));
const server = net.createServer(socket => {
  socket.setTimeout(2000, () => socket.destroy());
  socket.once("data", bytes => socket.end(Buffer.concat([Buffer.from(token), bytes])));
  socket.on("error", () => socket.destroy());
});
const ctl = readline.createInterface({input: process.stdin});
ctl.on("line", line => {
  const msg = JSON.parse(line);
  if (msg.op === "hello") {
    write({pid: process.pid, token, cwd: process.cwd(), entry: __filename, image: process.execPath});
  } else if (msg.op === "bind") {
    server.listen(0, "127.0.0.1", () => write({
      kind: "tcp4", address: server.address().address, port: server.address().port,
      bound_ns: Date.now() * 1e6
    }));
  }
});
ctl.on("close", () => { if (server.listening) server.close(); });
