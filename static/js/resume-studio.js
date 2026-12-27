// Resume Studio: the AI writes the resume, the person edits it on the page, saves it and downloads it.
(function () {
  const data = JSON.parse(document.getElementById('resume-data').textContent);
  const $ = (id) => document.getElementById(id);
  const sheet = $('resume-sheet');
  const form = $('resume-form');
  const copy = (x) => JSON.parse(JSON.stringify(x));
  let resume = copy(data.shown);
  let edited = data.edited;         // false: the resume simply follows the profile
  let unsaved = false;

  const say = (message, icon) => showToast(message, { icon: icon || 'alert-circle' });

  // ------------------------------------------------------------ the sheet --
  // Text from the AI is only ever set as text, never as HTML.
  function add(parent, tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text) el.textContent = text;
    parent.append(el);
    return el;
  }

  // A text that can be edited. path: where it belongs in `resume`, e.g. ['experience', 0, 'title'].
  function field(parent, tag, path, hint, className) {
    const el = add(parent, tag, className, path.reduce((x, k) => x[k], resume));
    el.contentEditable = 'plaintext-only';
    if (el.contentEditable !== 'plaintext-only') el.contentEditable = 'true';
    el.dataset.path = JSON.stringify(path);
    el.dataset.hint = hint;
    el.setAttribute('role', 'textbox');
    el.setAttribute('aria-label', hint);
    return el;
  }

  function adder(parent, label, work) {
    const button = add(parent, 'button', 'r-add', label);
    button.type = 'button';
    button.addEventListener('click', () => {
      const path = JSON.stringify(work());
      changed();
      draw();
      sheet.querySelector(`[data-path='${path}']`)?.focus();
    });
  }

  function points(parent, path, list) {
    const ul = add(parent, 'ul');
    list.forEach((_text, i) => field(ul, 'li', [...path, i], 'What you did'));
  }

  function draw() {
    sheet.replaceChildren();
    const head = add(sheet, 'header', 'r-head');
    field(head, 'h1', ['name'], 'Your name');
    field(head, 'p', ['headline'], 'Your profession', 'r-sub');
    field(head, 'p', ['contact'], 'Email, phone, city', 'r-sub mt-1');

    const block = (title, filled) => {
      const section = add(sheet, 'section', filled ? '' : 'is-empty');
      add(section, 'h2', '', title);
      return section;
    };
    field(block('Summary', resume.summary), 'p', ['summary'], 'Two or three sentences: who you are and what you do best');

    const jobs = block('Experience', resume.experience.length);
    resume.experience.forEach((job, i) => {
      const item = add(jobs, 'div', 'r-item');
      const line = add(item, 'p');
      field(add(line, 'strong'), 'span', ['experience', i, 'title'], 'Job title');
      line.append(', ');
      field(line, 'span', ['experience', i, 'company'], 'Company');
      const dates = add(item, 'p', 'r-sub' + (job.start || job.end ? '' : ' is-empty'));
      field(dates, 'span', ['experience', i, 'start'], 'Start');
      dates.append(' – ');
      field(dates, 'span', ['experience', i, 'end'], 'End');
      points(item, ['experience', i, 'points'], job.points);
      adder(item, '+ Add a point', () => { job.points.push(''); return ['experience', i, 'points', job.points.length - 1]; });
      adder(item, 'Remove this job', () => { resume.experience.splice(i, 1); return ['headline']; });
    });
    adder(jobs, '+ Add a job', () => {
      resume.experience.push({ title: '', company: '', start: '', end: '', points: [''] });
      return ['experience', resume.experience.length - 1, 'title'];
    });

    const study = block('Education', resume.education.length);
    resume.education.forEach((_row, i) => {
      const item = add(study, 'div', 'r-item');
      const line = add(item, 'p');
      field(add(line, 'strong'), 'span', ['education', i, 'qualification'], 'Qualification');
      line.append(' ');
      field(line, 'span', ['education', i, 'year'], 'Year');
      field(item, 'p', ['education', i, 'institution'], 'School or university', 'r-sub');
      adder(item, 'Remove', () => { resume.education.splice(i, 1); return ['headline']; });
    });
    adder(study, '+ Add education', () => {
      resume.education.push({ qualification: '', institution: '', year: '' });
      return ['education', resume.education.length - 1, 'qualification'];
    });

    const skills = block('Skills', resume.skills.length);
    resume.skills.forEach((_skill, i) => field(skills, 'span', ['skills', i], 'Skill', 'r-chip'));
    adder(skills, '+ Add a skill', () => { resume.skills.push(''); return ['skills', resume.skills.length - 1]; });

    resume.more.forEach((part, i) => {
      const section = add(sheet, 'section');
      field(section, 'h2', ['more', i, 'heading'], 'Heading');
      points(section, ['more', i, 'items'], part.items);
    });
  }

  function changed() {
    edited = unsaved = true;
    $('unsaved').hidden = false;
  }

  sheet.addEventListener('input', (e) => {
    const path = JSON.parse(e.target.dataset.path);
    const last = path.pop();
    path.reduce((x, k) => x[k], resume)[last] = e.target.textContent.replace(/\s+/g, ' ').trim();
    if (!e.target.textContent.trim()) e.target.textContent = '';        // the browser may leave a line break behind
    changed();
  });
  sheet.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter') return;                                      // every field is one line; Enter adds a point
    e.preventDefault();
    const path = JSON.parse(e.target.dataset.path);
    const index = path.pop();
    if (typeof index !== 'number') return;
    path.reduce((x, k) => x[k], resume).splice(index + 1, 0, '');
    changed();
    draw();
    sheet.querySelector(`[data-path='${JSON.stringify([...path, index + 1])}']`)?.focus();
  });

  document.querySelectorAll('input[name="template"]').forEach((radio) => radio.addEventListener('change', () => {
    sheet.className = sheet.className.replace(/tpl-\w+/, 'tpl-' + radio.value);
    unsaved = true;
    $('unsaved').hidden = false;
  }));

  // ------------------------------------------------- save, download, copy --
  form.addEventListener('submit', () => {
    form.elements.summary.value = resume.summary;
    form.elements.target_role.value = resume.headline || $('target-role').value.trim();
    form.elements.content.value = edited ? JSON.stringify(resume) : '';
    unsaved = false;
  });
  window.addEventListener('beforeunload', (e) => { if (unsaved) e.preventDefault(); });

  $('btn-pdf').addEventListener('click', () => {
    const title = document.title;
    document.title = `${resume.name || 'My'} - Resume`;                 // becomes the name of the PDF file
    window.print();
    document.title = title;
  });

  $('btn-word').addEventListener('click', (e) => busy(e.currentTarget, 'Preparing…', async () => {
    const res = await fetch('/api/seeker/resume/word', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ resume, template: form.elements.template.value }) });
    if (!res.ok) { say((await res.json().catch(() => ({}))).error || 'The Word file could not be made. Please try again.'); return; }
    const link = document.createElement('a');
    link.href = URL.createObjectURL(await res.blob());
    link.download = `${(resume.name || 'My').replace(/[^\p{L}\p{N} -]/gu, '')} - Resume.docx`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 10000);
  }));

  $('btn-copy').addEventListener('click', async () => {
    const r = resume;
    const part = (title, lines) => (lines.filter(Boolean).length ? ['', title.toUpperCase(), ...lines.filter(Boolean)] : []);
    const text = [r.name, r.headline, r.contact, ...part('Summary', [r.summary]),
      ...part('Experience', r.experience.flatMap((j) => [[j.title, j.company].filter(Boolean).join(', '),
        [j.start, j.end].filter(Boolean).join(' – '), ...j.points.filter(Boolean).map((p) => `- ${p}`)])),
      ...part('Education', r.education.map((s) => [s.qualification, s.institution, s.year].filter(Boolean).join(', '))),
      ...part('Skills', [r.skills.filter(Boolean).join(', ')]),
      ...r.more.flatMap((m) => part(m.heading, m.items.filter(Boolean).map((x) => `- ${x}`)))].join('\n');
    try {
      await navigator.clipboard.writeText(text);
      say('Copied.', 'check-circle-2');
    } catch (err) { say('Copying is blocked by your browser. Use Word instead.'); }
  });

  $('btn-starter')?.addEventListener('click', (e) => {
    if (resume.summary && !confirm('Replace your current summary?')) return;
    resume.summary = e.currentTarget.dataset.text;
    changed();
    draw();
  });
  $('btn-from-profile').addEventListener('click', () => {
    if (!confirm('Replace this resume with the details of your profile?')) return;
    resume = copy(data.profile);
    changed();
    edited = false;
    draw();
  });

  // ------------------------------------------------------------- the file --
  const input = $('resume-file');
  const zone = $('drop-zone');
  let file = null;
  function choose(chosen) {
    file = chosen || null;
    $('file-name-label').textContent = file ? `✓ ${file.name}` : 'Choose a file or drop it here';
    $('btn-remove-file').hidden = !file;
    if (!file) input.value = '';
  }
  zone.addEventListener('click', (e) => { if (e.target !== input) input.click(); });
  zone.addEventListener('dragover', (e) => e.preventDefault());
  zone.addEventListener('drop', (e) => { e.preventDefault(); choose(e.dataTransfer.files[0]); });
  input.addEventListener('change', () => choose(input.files[0]));
  $('btn-remove-file').addEventListener('click', () => choose(null));

  // --------------------------------------------------------------- the AI --
  async function busy(button, label, work) {
    const before = button.innerHTML;
    button.disabled = true;
    button.textContent = label;
    try { await work(); } catch (err) { say('No connection. Please try again.'); }
    button.disabled = false;
    button.innerHTML = before;
  }

  async function ask(url) {
    const error = $('studio-error');
    error.hidden = true;
    const body = new FormData();
    body.append('target_role', $('target-role').value.trim());
    body.append('resume_text', $('resume-paste').value.trim());
    body.append('job_ad', $('job-ad').value.trim());
    if ($('use-profile')?.checked) body.append('use_profile', '1');
    if (file) body.append('resume_file', file);
    const res = await fetch(url, { method: 'POST', body });
    if (res.status === 401) { goToSeekerLogin(); return null; }
    const answer = await res.json().catch(() => ({}));
    if (answer.ok) return answer;
    error.textContent = answer.error || 'Something went wrong. Please try again.';
    error.hidden = false;
    return null;
  }

  $('btn-generate').addEventListener('click', (e) => {
    if (edited && !confirm('This replaces the resume below. Continue?')) return;
    busy(e.currentTarget, 'Writing your resume…', async () => {
      const answer = await ask('/api/seeker/resume/generate');
      if (!answer) return;
      resume = answer.resume;
      changed();
      draw();
      $('after-generate').hidden = false;
      $('check-list').hidden = !answer.check.length;
      $('check-list').textContent = `Please check these. They are not written this way in what you told us: ${answer.check.join(', ')}`;
      $('questions').hidden = !answer.questions.length;
      $('questions-list').replaceChildren();
      answer.questions.forEach((q) => add($('questions-list'), 'li', '', q));
      $('btn-add-skills').hidden = !resume.skills.length;
      $('my-resume').scrollIntoView({ behavior: 'smooth' });
    });
  });

  $('btn-add-skills').addEventListener('click', (e) => busy(e.currentTarget, 'Saving…', async () => {
    const answer = await seekerPost('/api/seeker/resume/apply-to-profile', { skills: resume.skills.filter(Boolean) });
    if (answer) say('The skills are in your profile now.', 'check-circle-2');
  }));

  $('btn-analyze').addEventListener('click', (e) => busy(e.currentTarget, 'Reading your resume…', async () => {
    const answer = await ask('/api/seeker/resume/analyze');
    if (!answer) return;
    const report = answer.report;
    $('review-source').textContent = report.source === 'ai' ? 'AI review' : 'Basic check';
    $('review-text').textContent = report.summary_review;
    const lists = $('review-lists');
    lists.replaceChildren();
    [['What is good', report.strengths], ['What to improve', report.improve],
      [`Asked for in ${report.role} jobs, and in your resume`, report.role_have],
      ['Often asked for, but not in your resume. Add them only if they are true for you', [...report.role_missing, ...report.missing_keywords]],
    ].forEach(([title, items]) => {
      if (!items.length) return;
      const box = add(lists, 'div');
      add(box, 'p', 'text-xs font-bold uppercase tracking-wider text-cyan-300', title);
      const ul = add(box, 'ul', 'list-disc pl-5 text-sm text-cream/80');
      items.forEach((x) => add(ul, 'li', '', x));
    });
    $('review-box').hidden = false;
    $('review-box').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }));

  draw();
})();
