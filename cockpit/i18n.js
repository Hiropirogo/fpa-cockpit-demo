(() => {
  'use strict';
  if (typeof MutationObserver !== 'function') return;
  const body = document.body;
  const root = document.documentElement;
  const dictionary = /*__I18N_JSON__*/null;
  const controls = document.querySelector('#cockpit-language');
  const hasJapanese = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}]/u;
  const localizable = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}。、（）＝＋：・]/u;
  const punctuation = { '。': '. ', '、': ', ', '（': ' (', '）': ')', '＝': '=', '＋': '+', '：': ': ', '・': ' · ' };
  const localPunctuation = text => text.replace(/[。、（）＝＋：・]/g, char => punctuation[char]);
  const attributes = ['aria-label', 'aria-description', 'title', 'placeholder'];
  const textSources = new WeakMap();
  const attributeSources = new WeakMap();
  const normalize = text => text.trim().replace(/\s+/g, ' ');
  const numeric = /\d+(?:[.,]\d+)*/g;
  const numberSignature = text => text.replace(numeric, '#');
  const numberList = text => text.match(numeric) || [];
  const patterns = new Map();

  // A reusable pattern must translate the wording without changing the values.
  for (const [source, target] of Object.entries(dictionary.messages)) {
    const numbers = numberList(source);
    if (!numbers.length || numbers.join() !== numberList(target).join()) continue;
    patterns.set(numberSignature(source), numberSignature(target));
  }
  const currencyUnits = {
    '億円': 'JPY 100m', '百万円': 'JPY million', '円': 'yen',
    'ドル': 'USD', '元': 'CNY', 'ペソ': 'MXN', 'ポイント': 'percentage points',
    '日': 'days', '件': 'items', '回': 'times', 'か月': 'months'
  };
  const currencies = '億円|百万円|円|ドル|元|ペソ|ポイント|か月|日|件|回';
  const amountPattern = new RegExp('^([+＋−-]?\\s*\\d+(?:[.,]\\d+)*)\\s*(' + currencies + ')$');
  const termKeys = Object.keys(dictionary.terms).sort((a, b) => b.length - a.length);
  const escape = value => value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const termPattern = new RegExp(termKeys.map(escape).join('|'), 'g');
  let language = root.dataset.defaultLanguage === 'en' ? 'en' : 'ja';

  const decimal = /\d+\.\d+/g;
  const scenarioMark = /^(基本|上振れ|下振れ|予算) ([+＋−-]?\d.+)$/;
  const calculationSuffix = '計算の根拠を見る';

  function english(source) {
    const key = normalize(source);
    if (!hasJapanese.test(key)) return localPunctuation(source);
    const amount = key.match(amountPattern);
    const scenario = key.match(scenarioMark);
    const numberTemplate = dictionary.numbers[key.replace(decimal, '¶')];
    let result;
    if (key !== calculationSuffix && key.endsWith(calculationSuffix)) {
      const label = key.slice(0, -calculationSuffix.length).replace(/[\s　]+$/, '');
      result = english(label) + ' — ' + dictionary.terms[calculationSuffix];
    } else if (scenario) {
      result = dictionary.terms[scenario[1]] + ' ' + english(scenario[2]);
    } else if (amount) {
      result = amount[1].replace('＋', '+') + '\u00a0' + currencyUnits[amount[2]];
    } else if (numberTemplate) {
      const values = key.match(decimal);
      result = numberTemplate.replace(/\{(\d+)\}/g, (_, index) => values[index]);
    } else if (Object.hasOwn(dictionary.messages, key)) {
      result = dictionary.messages[key];
    } else {
      const template = patterns.get(numberSignature(key));
      const values = numberList(key);
      if (template) {
        let index = 0;
        result = template.replace(/#/g, () => values[index++]);
      } else {
        result = key.replace(termPattern, match => dictionary.terms[match]);
      }
    }
    return source.match(/^\s*/)[0] + localPunctuation(result) + source.match(/\s*$/)[0];
  }

  function translateText(node) {
    if (node.parentElement?.closest('script, style, #cockpit-language, [data-language-fixed]')) return;
    const current = node.nodeValue;
    const previous = textSources.get(node);
    const source = previous?.shown === current ? previous.original : current;
    if (!source || !localizable.test(source)) return;
    const shown = language === 'en' ? english(source) : source;
    textSources.set(node, {original: source, shown});
    if (shown !== current) node.nodeValue = shown;
  }

  function translateAttributes(element) {
    if (element.closest('#cockpit-language, [data-language-fixed]')) return;
    const state = attributeSources.get(element) || {};
    for (const name of attributes) {
      const current = element.getAttribute(name);
      const source = state[name]?.shown === current ? state[name].original : current;
      if (!source || !localizable.test(source)) continue;
      const shown = language === 'en' ? english(source) : source;
      state[name] = {original: source, shown};
      if (shown !== current) element.setAttribute(name, shown);
    }
    if (Object.keys(state).length) attributeSources.set(element, state);
  }

  function translateTree(node) {
    if (node.nodeType === Node.TEXT_NODE) {
      translateText(node);
    } else if (node.nodeType === Node.ELEMENT_NODE) {
      if (node.matches('script, style, #cockpit-language, [data-language-fixed]')) return;
      translateAttributes(node);
      for (const child of node.childNodes) translateTree(child);
    }
  }

  const observe = () => observer.observe(body, {
    subtree: true, childList: true, characterData: true,
    attributes: true, attributeFilter: attributes
  });
  const observer = new MutationObserver(records => {
    observer.disconnect();
    for (const record of records) {
      if (record.type === 'childList') record.addedNodes.forEach(translateTree);
      else if (record.type === 'characterData') translateText(record.target);
      else translateAttributes(record.target);
    }
    observe();
  });

  function setLanguage(next) {
    observer.disconnect();
    language = next;
    root.lang = next;
    document.title = next === 'en' ? 'FP&A Executive Cockpit' : '経営コックピット（架空データ）';
    controls.setAttribute('aria-label', next === 'en' ? 'Dashboard language' : '画面の言語');
    for (const button of controls.querySelectorAll('button')) {
      button.setAttribute('aria-pressed', String(button.dataset.locale === next));
    }
    translateTree(body);
    observe();
  }

  controls.addEventListener('click', event => {
    const button = event.target.closest('button[data-locale]');
    if (button && button.dataset.locale !== language) setLanguage(button.dataset.locale);
  });
  setLanguage(language);
})();
