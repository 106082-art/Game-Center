(() => {
  'use strict';

  const byId = id => document.getElementById(id);
  const views = {
    lock: byId('lock-view'),
    loading: byId('loading-view'),
    loadError: byId('load-error-view'),
    setup: byId('setup-view'),
    quiz: byId('quiz-view'),
    results: byId('results-view')
  };

  const state = {
    questions: [],
    letters: [],
    mode: 'all',
    letter: '',
    round: [],
    currentIndex: 0,
    correct: 0,
    wrong: [],
    awaitingAdvance: false
  };

  function showView(name) {
    Object.entries(views).forEach(([key, element]) => {
      element.hidden = key !== name;
    });
  }

  function setMessage(element, message, kind = '') {
    element.textContent = message;
    element.classList.toggle('is-error', kind === 'error');
    element.classList.toggle('is-good', kind === 'good');
  }

  async function readJson(response) {
    try {
      return await response.json();
    } catch {
      return {};
    }
  }

  function safeError(data, fallback) {
    return data && typeof data.error === 'string' && data.error.trim()
      ? data.error.trim()
      : fallback;
  }

  async function fetchQuestionBank() {
    showView('loading');
    try {
      const response = await fetch('/api/bldl/questions', {
        method: 'GET',
        headers: { Accept: 'application/json' },
        credentials: 'same-origin'
      });
      const data = await readJson(response);
      if (!response.ok) throw new Error(safeError(data, '目前無法讀取題庫，請稍後再試。'));
      if (!Array.isArray(data.questions) || data.questions.length === 0) {
        throw new Error('題庫目前沒有可練習的項目。');
      }

      state.questions = data.questions
        .filter(item => item && typeof item.abbr === 'string' && typeof item.answer === 'string')
        .map(item => ({ abbr: item.abbr, answer: item.answer }));
      if (!state.questions.length) throw new Error('題庫資料格式目前無法讀取。');

      const providedLetters = Array.isArray(data.available_letters)
        ? data.available_letters.filter(letter => typeof letter === 'string' && letter.trim())
        : [];
      state.letters = providedLetters.length
        ? [...new Set(providedLetters.map(letter => letter.trim().toUpperCase()))]
        : [...new Set(state.questions.map(item => item.abbr.charAt(0).toUpperCase()))];

      const select = byId('letter-select');
      select.replaceChildren();
      state.letters.forEach(letter => {
        const option = document.createElement('option');
        option.value = letter;
        option.textContent = letter;
        select.append(option);
      });
      state.letter = state.letters[0] || '';
      if (state.letter) select.value = state.letter;
      setMessage(byId('setup-message'), '');
      showView('setup');
      byId('question-count').focus();
    } catch (error) {
      byId('load-error-copy').textContent = error.message || '請確認連線後再試一次。';
      showView('loadError');
      byId('retry-load').focus();
    }
  }

  byId('unlock-form').addEventListener('submit', async event => {
    event.preventDefault();
    const input = byId('unlock-password');
    const button = byId('unlock-button');
    const password = input.value;
    if (!password.trim()) {
      setMessage(byId('unlock-message'), '請輸入通行密碼。', 'error');
      input.focus();
      return;
    }

    button.disabled = true;
    button.textContent = '驗證中…';
    setMessage(byId('unlock-message'), '正在驗證通行密碼…');
    try {
      const response = await fetch('/api/bldl/unlock', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Accept: 'application/json'
        },
        credentials: 'same-origin',
        body: JSON.stringify({ password })
      });
      const data = await readJson(response);
      if (!response.ok || data.ok !== true) {
        throw new Error(safeError(data, response.status === 503
          ? '題庫服務暫時無法使用，請稍後再試。'
          : '通行密碼不正確，請再試一次。'));
      }
      input.value = '';
      setMessage(byId('unlock-message'), '');
      await fetchQuestionBank();
    } catch (error) {
      setMessage(byId('unlock-message'), error.message || '解鎖失敗，請稍後再試。', 'error');
      input.focus();
    } finally {
      button.disabled = false;
      button.innerHTML = '<span class="button-icon" aria-hidden="true">↗</span>解鎖題庫';
    }
  });

  byId('retry-load').addEventListener('click', fetchQuestionBank);
  byId('return-to-lock').addEventListener('click', () => {
    showView('lock');
    byId('unlock-password').focus();
  });

  function setMode(mode) {
    state.mode = mode;
    byId('mode-all').setAttribute('aria-pressed', String(mode === 'all'));
    byId('mode-letter').setAttribute('aria-pressed', String(mode === 'letter'));
    byId('letter-field').hidden = mode !== 'letter';
    const help = byId('count-help');
    help.textContent = mode === 'letter'
      ? '輸入正整數。指定字母輸入 20 題時，會將該字母題目全部打亂考一次。'
      : '輸入正整數。全部字母模式會以隨機抽題完成回合。';
    setMessage(byId('setup-message'), '');
  }

  byId('mode-all').addEventListener('click', () => setMode('all'));
  byId('mode-letter').addEventListener('click', () => setMode('letter'));
  byId('letter-select').addEventListener('change', event => {
    state.letter = event.target.value;
    setMessage(byId('setup-message'), '');
  });

  function shuffled(items) {
    const copy = items.slice();
    for (let index = copy.length - 1; index > 0; index -= 1) {
      const swapIndex = Math.floor(Math.random() * (index + 1));
      [copy[index], copy[swapIndex]] = [copy[swapIndex], copy[index]];
    }
    return copy;
  }

  function buildRound() {
    const rawCount = byId('question-count').value.trim();
    if (!/^[0-9]+$/.test(rawCount) || Number(rawCount) <= 0 || Number(rawCount) > 9999 || !Number.isSafeInteger(Number(rawCount))) {
      setMessage(byId('setup-message'), '題數請輸入 1 至 9999 之間的正整數。', 'error');
      byId('question-count').focus();
      return false;
    }
    const requestedCount = Number(rawCount);
    let pool = state.questions;
    if (state.mode === 'letter') {
      if (!state.letter) {
        setMessage(byId('setup-message'), '目前沒有可選的練習字母。', 'error');
        return false;
      }
      pool = state.questions.filter(item => item.abbr.toUpperCase().startsWith(state.letter));
      if (!pool.length) {
        setMessage(byId('setup-message'), '這個字母目前沒有可練習的題目。', 'error');
        return false;
      }
    }

    if (state.mode === 'letter' && requestedCount === 20) {
      state.round = shuffled(pool);
    } else {
      state.round = Array.from({ length: requestedCount }, () => pool[Math.floor(Math.random() * pool.length)]);
    }
    state.currentIndex = 0;
    state.correct = 0;
    state.wrong = [];
    state.awaitingAdvance = false;
    byId('round-total').textContent = String(state.round.length).padStart(2, '0');
    byId('round-correct').textContent = '00';
    byId('round-mode').textContent = state.mode === 'all' ? 'ALL' : state.letter;
    byId('round-mode-copy').textContent = state.mode === 'all' ? '全部字母' : '指定字母';
    showView('quiz');
    renderQuestion();
    return true;
  }

  byId('start-round').addEventListener('click', buildRound);
  byId('question-count').addEventListener('keydown', event => {
    if (event.key === 'Enter') {
      event.preventDefault();
      buildRound();
    }
  });

  function renderQuestion() {
    if (state.currentIndex >= state.round.length) {
      renderResults();
      return;
    }
    const question = state.round[state.currentIndex];
    const currentNumber = state.currentIndex + 1;
    byId('question-progress').textContent = `第 ${currentNumber} 題 / ${state.round.length}`;
    byId('quiz-progress').setAttribute('aria-valuemax', String(state.round.length));
    byId('quiz-progress').setAttribute('aria-valuenow', String(state.currentIndex));
    byId('quiz-progress-fill').style.width = `${(state.currentIndex / state.round.length) * 100}%`;
    byId('question-abbr').textContent = question.abbr;
    byId('answer-input').value = '';
    byId('answer-input').disabled = false;
    byId('answer-submit').disabled = false;
    byId('answer-submit').textContent = '送出答案';
    state.awaitingAdvance = false;
    const feedback = byId('quiz-feedback');
    feedback.textContent = '輸入答案後送出，前後空白會自動略過。';
    feedback.className = 'quiz-feedback is-neutral';
    byId('answer-input').focus();
  }

  byId('answer-form').addEventListener('submit', event => {
    event.preventDefault();
    if (state.awaitingAdvance) {
      state.currentIndex += 1;
      renderQuestion();
      return;
    }

    const answerInput = byId('answer-input');
    const userAnswer = answerInput.value.trim();
    const feedback = byId('quiz-feedback');
    if (!userAnswer) {
      feedback.textContent = '請先輸入答案。';
      feedback.className = 'quiz-feedback is-error';
      answerInput.focus();
      return;
    }

    const question = state.round[state.currentIndex];
    if (userAnswer === question.answer) {
      state.correct += 1;
      byId('round-correct').textContent = String(state.correct).padStart(2, '0');
      feedback.textContent = `答對了。${question.abbr} 的意思是「${question.answer}」。`;
      feedback.className = 'quiz-feedback is-good';
    } else {
      state.wrong.push({ abbr: question.abbr, playerAnswer: userAnswer, answer: question.answer });
      feedback.textContent = `這題答錯了。${question.abbr} 的正確意思是「${question.answer}」。`;
      feedback.className = 'quiz-feedback is-error';
    }

    state.awaitingAdvance = true;
    answerInput.disabled = true;
    byId('answer-submit').textContent = state.currentIndex === state.round.length - 1 ? '看本回合結果' : '下一題';
    byId('answer-submit').focus();
  });

  function renderResults() {
    const total = state.round.length;
    const percent = total ? ((state.correct / total) * 100).toFixed(1) : '0.0';
    byId('result-total').textContent = String(total);
    byId('result-correct').textContent = String(state.correct);
    byId('result-percent').textContent = `${percent}%`;
    byId('review-count').textContent = `${state.wrong.length} 題`;

    const review = byId('review-list');
    review.replaceChildren();
    if (!state.wrong.length) {
      const empty = document.createElement('p');
      empty.className = 'review-empty';
      empty.textContent = '全數答對，沒有錯題需要複習。';
      review.append(empty);
    } else {
      state.wrong.forEach((item, index) => {
        const row = document.createElement('article');
        row.className = 'review-item';
        const abbreviation = document.createElement('p');
        abbreviation.className = 'review-abbr';
        abbreviation.textContent = `${String(index + 1).padStart(2, '0')} · ${item.abbr}`;

        const copy = document.createElement('div');
        copy.className = 'review-copy';
        const yourAnswer = document.createElement('span');
        yourAnswer.append('你的答案：');
        const yourAnswerValue = document.createElement('strong');
        yourAnswerValue.textContent = item.playerAnswer;
        yourAnswer.append(yourAnswerValue);

        const rightAnswer = document.createElement('span');
        rightAnswer.append('正確意思：');
        const rightAnswerValue = document.createElement('strong');
        rightAnswerValue.textContent = item.answer;
        rightAnswer.append(rightAnswerValue);

        copy.append(yourAnswer, rightAnswer);
        row.append(abbreviation, copy);
        review.append(row);
      });
    }
    byId('quiz-progress').setAttribute('aria-valuenow', String(total));
    byId('quiz-progress-fill').style.width = '100%';
    showView('results');
    byId('again-button').focus();
  }

  function returnToSetup() {
    setMessage(byId('setup-message'), '');
    showView('setup');
    byId('start-round').focus();
  }
  byId('results-setup-button').addEventListener('click', returnToSetup);
  byId('again-button').addEventListener('click', () => {
    if (buildRound()) byId('answer-input').focus();
  });

  if (byId('bldl-app').dataset.unlocked === 'true') {
    fetchQuestionBank();
  }
})();
