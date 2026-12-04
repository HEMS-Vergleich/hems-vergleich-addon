/* Auswahlfeld mit Suche. items: [{value, label, sub, group}] in Anzeigereihenfolge. */
function Combo(root, { placeholder, onChange }) {
  let items = [], value = '', active = -1, shown = [];
  root.classList.add('combo');
  const input = document.createElement('input');
  input.type = 'text';
  input.placeholder = placeholder || 'Suchen …';
  input.autocomplete = 'off';
  input.setAttribute('role', 'combobox');
  input.setAttribute('aria-expanded', 'false');
  if (root.dataset.label) input.setAttribute('aria-label', root.dataset.label);
  const clear = document.createElement('button');
  clear.type = 'button'; clear.className = 'combo-clear'; clear.textContent = '×';
  clear.setAttribute('aria-label', 'Auswahl entfernen');
  const list = document.createElement('div');
  list.className = 'combo-list'; list.hidden = true; list.setAttribute('role', 'listbox');
  root.append(input, clear, list);

  const text = () => {
    const item = items.find(i => i.value === value);
    return item ? item.label : value;
  };
  function show() {
    input.value = text();
    clear.hidden = !value;
    input.title = value;
  }
  function close() { list.hidden = true; input.setAttribute('aria-expanded', 'false'); show(); }
  function choose(next) {
    value = next; close(); onChange(value);
  }
  function render(query) {
    const words = query.toLowerCase().split(/\s+/).filter(Boolean);
    shown = items.filter(i => words.every(w => `${i.label} ${i.sub || ''}`.toLowerCase().includes(w)));
    list.textContent = '';
    let group = null;
    shown.slice(0, 200).forEach((item, index) => {
      if (item.group && item.group !== group) {
        group = item.group;
        const head = document.createElement('div');
        head.className = 'combo-group'; head.textContent = group;
        list.append(head);
      }
      const option = document.createElement('div');
      option.className = 'combo-option' + (index === active ? ' active' : '') + (item.value === value ? ' selected' : '');
      option.setAttribute('role', 'option');
      option.textContent = item.label;
      if (item.sub) {
        const sub = document.createElement('small');
        sub.textContent = item.sub; option.append(sub);
      }
      option.addEventListener('mousedown', e => { e.preventDefault(); choose(item.value); input.blur(); });
      list.append(option);
    });
    if (!shown.length) {
      const empty = document.createElement('div');
      empty.className = 'combo-group';
      empty.textContent = items.length ? 'Keine Treffer' : 'Keine passenden Einträge gefunden';
      list.append(empty);
    }
  }
  function open() {
    active = -1; render(''); list.hidden = false; input.setAttribute('aria-expanded', 'true');
  }
  input.addEventListener('focus', () => { open(); input.select(); });
  input.addEventListener('click', () => { if (list.hidden) open(); });
  input.addEventListener('input', () => { active = 0; list.hidden = false; render(input.value); });
  input.addEventListener('blur', close);
  input.addEventListener('keydown', e => {
    if (e.key === 'Escape') { input.blur(); return; }
    if (e.key === 'Enter' && !list.hidden && shown[active]) { e.preventDefault(); choose(shown[active].value); input.blur(); return; }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      if (list.hidden) open();
      active = Math.max(0, Math.min(shown.length - 1, active + (e.key === 'ArrowDown' ? 1 : -1)));
      render(input.value === text() ? '' : input.value);
      list.querySelector('.active')?.scrollIntoView({ block: 'nearest' });
    }
  });
  clear.addEventListener('click', () => choose(''));
  return {
    setItems(next) { items = next; show(); },
    set(next) { value = next || ''; show(); },
    get() { return value; }
  };
}
