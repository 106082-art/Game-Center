(() => {
  'use strict';

  const entry = document.getElementById('bldl-entry');
  const app = document.querySelector('[data-bldl-unlocked]');
  const dialog = document.getElementById('bldl-unlock-dialog');
  const form = document.getElementById('bldl-unlock-form');
  const passwordInput = document.getElementById('bldl-password');
  const message = document.getElementById('bldl-password-message');
  const submitButton = document.getElementById('bldl-unlock-submit');
  const closeButton = document.getElementById('bldl-dialog-close');

  function showMessage(text, isError = false) {
    message.textContent = text;
    message.classList.toggle('is-error', isError);
  }

  entry.addEventListener('click', event => {
    if (app.dataset.bldlUnlocked === 'true') return;
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;

    event.preventDefault();
    if (!dialog.open) {
      form.reset();
      showMessage('');
      dialog.showModal();
      passwordInput.focus();
    }
  });

  closeButton.addEventListener('click', () => dialog.close());
  dialog.addEventListener('click', event => {
    if (event.target === dialog) dialog.close();
  });
  dialog.addEventListener('close', () => {
    form.reset();
    showMessage('');
    submitButton.disabled = false;
    submitButton.textContent = '驗證並開始';
  });

  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (!passwordInput.value.trim()) {
      showMessage('請輸入通行密碼。', true);
      passwordInput.focus();
      return;
    }

    submitButton.disabled = true;
    submitButton.textContent = '驗證中…';
    showMessage('正在驗證通行密碼…');

    try {
      const response = await fetch('/api/bldl/unlock', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Accept: 'application/json'
        },
        credentials: 'same-origin',
        body: JSON.stringify({ password: passwordInput.value })
      });
      let data = {};
      try {
        data = await response.json();
      } catch {
        data = {};
      }

      if (!response.ok || data.ok !== true) {
        const fallback = response.status === 503
          ? '密碼服務暫時無法使用，請稍後再試。'
          : '密碼錯誤，請再試一次。';
        showMessage(typeof data.error === 'string' && data.error.trim() ? data.error : fallback, true);
        passwordInput.focus();
        return;
      }

      passwordInput.value = '';
      window.location.assign('/bldl');
    } catch {
      showMessage('連線失敗，請稍後再試。', true);
      passwordInput.focus();
    } finally {
      if (dialog.open) {
        submitButton.disabled = false;
        submitButton.textContent = '驗證並開始';
      }
    }
  });
})();
