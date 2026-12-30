// No timer or listener. The parent owns the sole writer and EOF ends the fixture.
const { createInterface } = require('node:readline')
const { randomUUID } = require('node:crypto')

const id = randomUUID()
const loaded = 'FIXTURE_REVISION'
createInterface({ input: process.stdin, crlfDelay: Infinity }).on('line', line => {
  const request = JSON.parse(line)
  if (request.move) process.chdir(request.move)
  process.stdout.write(JSON.stringify({
    pid: process.pid, id, exe: process.execPath, cwd: process.cwd(),
    entry: __filename, loaded, challenge: request.challenge
  }) + '\n')
})
