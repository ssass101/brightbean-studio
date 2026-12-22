/**
 * Sends a video from the browser straight to the storage bucket.
 *
 * Resolves with the upload_id to hand to the usual upload endpoint in place of
 * the file, or with null when the file has to go through the app instead: not a
 * video, no bucket, or the bucket turned the browser away (CORS not set up).
 * Rejects with { status, responseText } like a failed XHR; status 0 means the
 * connection dropped halfway.
 */
window.directUpload = function (startUrl, file, csrfToken, onProgress) {
  'use strict';

  if (!/\.(mp4|mov|avi|webm)$/i.test(file.name)) return Promise.resolve(null);

  var body = new FormData();
  body.append('filename', file.name);
  body.append('size', file.size);

  return fetch(startUrl, { method: 'POST', headers: { 'X-CSRFToken': csrfToken }, body: body })
    .catch(function () {
      throw { status: 0, responseText: '' };
    })
    .then(function (response) {
      // A 5xx here says nothing about the file; the app route may still work.
      if (response.status >= 500) return { direct: false };
      if (!response.ok) {
        return response.text().then(function (text) {
          throw { status: response.status, responseText: text };
        });
      }
      return response.json();
    })
    .then(function (target) {
      if (!target.direct) return null;
      return new Promise(function (resolve, reject) {
        var xhr = new XMLHttpRequest();
        var sent = 0;
        xhr.upload.addEventListener('progress', function (e) {
          sent = e.loaded;
          if (e.lengthComputable && onProgress) onProgress(e.loaded / e.total);
        });
        xhr.addEventListener('load', function () {
          resolve(xhr.status >= 200 && xhr.status < 300 ? target.upload_id : null);
        });
        xhr.addEventListener('error', function () {
          // Blocked by CORS or CSP before the first byte: use the app route.
          if (sent === 0) resolve(null);
          else reject({ status: 0, responseText: '' });
        });
        xhr.open(target.method, target.url);
        Object.keys(target.headers).forEach(function (name) {
          xhr.setRequestHeader(name, target.headers[name]);
        });
        xhr.send(file);
      });
    });
};
