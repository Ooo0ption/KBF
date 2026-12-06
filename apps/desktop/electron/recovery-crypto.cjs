// Private engine channel: secrets never pass through renderer IPC or logs.
const { createInterface } = require('node:readline');

function attachRecoveryCrypto(stream, safeStorage) {
  const lines = createInterface({ input: stream });
  stream.on('error', () => lines.close());
  lines.on('line', line => {
    let response;
    try {
      if (line.length > 8_000_000 || !safeStorage.isEncryptionAvailable()) throw new Error();
      const request = JSON.parse(line);
      if (typeof request.data !== 'string' || typeof request.decrypt !== 'boolean') throw new Error();
      const input = Buffer.from(request.data, 'base64');
      const result = request.decrypt
        ? Buffer.from(safeStorage.decryptString(input), 'utf8')
        : safeStorage.encryptString(input.toString('utf8'));
      response = { data: result.toString('base64') };
    } catch {
      response = { error: 'credential_storage_unavailable' };
    }
    if (!stream.destroyed) stream.write(JSON.stringify(response) + '\n');
  });
}

module.exports = { attachRecoveryCrypto };
