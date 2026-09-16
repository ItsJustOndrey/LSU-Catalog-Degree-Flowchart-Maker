const ui = {
  degree: document.querySelector('#degree'),
  concentration: document.querySelector('#concentration'),
  concentrationLabel: document.querySelector('#concentrationLabel'),
  term: document.querySelector('#term'),
  generate: document.querySelector('#generate'),
  flowchart: document.querySelector('#flowchart'),
  status: document.querySelector('#status'),
  title: document.querySelector('#planTitle'),
  credits: document.querySelector('#planCredits'),
  notice: document.querySelector('#planNotice'),
  source: document.querySelector('#sourceLink'),
  details: document.querySelector('#details'),
  detailType: document.querySelector('#detailType'),
  detailName: document.querySelector('#detailName'),
  detailDescription: document.querySelector('#detailDescription'),
  courseFacts: document.querySelector('#courseFacts'),
  prerequisite: document.querySelector('#detailPrereq'),
  corequisite: document.querySelector('#detailCoreq'),
  options: document.querySelector('#options'),
  catalogName: document.querySelector('#catalogName')
};

let catalog;
let programIndex = [];
let currentProgram;
let currentConcentration;
let displayedSemesters = [];
let selectingProgram = false;

const escapeHtml = (value = '') => String(value).replace(/[&<>'"]/g, character => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;'
})[character]);

function termForSemester(number) {
  const [season, yearText] = ui.term.value.split('-');
  const offset = number - 1;
  const isFallStart = season === 'fall';
  const semesterSeason = isFallStart
    ? (offset % 2 === 0 ? 'Fall' : 'Spring')
    : (offset % 2 === 0 ? 'Spring' : 'Fall');
  const yearOffset = isFallStart ? Math.floor((offset + 1) / 2) : Math.floor(offset / 2);
  return `${semesterSeason} ${Number(yearText) + yearOffset}`;
}

function itemLabel(item) {
  return item.kind === 'course' ? item.title : item.label;
}

function itemCode(item) {
  if (item.kind === 'course') return item.code;
  if (item.kind === 'elective') return 'ELECTIVE';
  if (item.kind === 'gened') return 'GEN ED';
  return 'REQUIREMENT';
}

function semesterCredits(semester) {
  if (semester.credits !== undefined && semester.credits !== null) return Number(semester.credits);
  return semester.items.reduce((sum, item) => sum + Number(item.credits || 0), 0);
}

function buildAdvisedPlan(concentration) {
  const semesters = concentration.semesters;
  const totals = semesters.map(semesterCredits);
  const total = totals.reduce((sum, credits) => sum + credits, 0);
  const issues = [];
  if (semesters.length !== 8) issues.push(`LSU publishes this path as ${semesters.length} semesters`);
  const outOfRange = totals.filter(credits => credits < 12 || credits > 18);
  if (outOfRange.length) issues.push(`published semester totals outside 12–18 credits: ${outOfRange.join(', ')}`);
  if (concentration.totalCredits && total !== Number(concentration.totalCredits)) {
    issues.push(`semester totals add to ${total}, while LSU lists ${concentration.totalCredits} degree credits`);
  }
  return { semesters, warning: issues.length ? `${issues.join('; ')}.` : '' };
}

function renderPlan() {
  currentProgram = catalog.programs.find(program => program.id === ui.degree.value) || catalog.programs[0];
  currentConcentration = currentProgram.concentrations.find(value => value.id === ui.concentration.value) || currentProgram.concentrations[0];
  const advisedPlan = buildAdvisedPlan(currentConcentration);
  displayedSemesters = advisedPlan.semesters;
  ui.title.textContent = currentProgram.name + (currentProgram.concentrations.length > 1 ? ` · ${currentConcentration.name}` : '');
  ui.credits.textContent = `${currentConcentration.totalCredits} degree credits · ${displayedSemesters.length} semesters`;
  ui.notice.textContent = advisedPlan.warning;
  ui.notice.classList.toggle('hidden', !advisedPlan.warning);
  ui.source.href = currentProgram.url;
  ui.source.classList.remove('hidden');
  ui.status.classList.add('hidden');
  ui.flowchart.classList.remove('hidden');
  ui.details.classList.remove('open');
  ui.flowchart.innerHTML = displayedSemesters.map(semester => {
    const total = semesterCredits(semester);
    const cards = semester.items.map((item, itemIndex) => `
      <button class="course ${item.kind === 'course' ? 'required' : item.kind}" data-semester="${semester.number}" data-item="${itemIndex}">
        <code>${escapeHtml(itemCode(item))}</code>
        <h4>${escapeHtml(itemLabel(item))}</h4>
        <div class="course-meta"><span>${item.credits || 'Variable'} credits</span><b>${item.kind === 'course' ? 'Required' : item.kind === 'gened' ? 'General ed.' : item.kind === 'elective' ? 'View choices' : 'Requirement'}</b></div>
      </button>`).join('');
    return `<article class="semester"><div class="semester-head"><strong>${termForSemester(semester.number)}</strong><span>${total} cr.</span></div>${cards}</article>`;
  }).join('');
  ui.flowchart.querySelectorAll('.course').forEach(card => card.addEventListener('click', () => {
    const semester = displayedSemesters.find(value => value.number === Number(card.dataset.semester));
    showDetail(semester.items[Number(card.dataset.item)]);
  }));
}

function showDetail(item) {
  ui.details.classList.add('open');
  ui.options.innerHTML = '';
  if (item.kind === 'course') {
    const detail = catalog.courses[item.code] || item;
    ui.detailType.textContent = 'Course detail';
    ui.detailName.textContent = `${item.code} · ${item.title}`;
    ui.detailDescription.textContent = `Scheduled in semester ${displayedSemesters.find(s => s.items.includes(item)).number} of the advised ${currentConcentration.name} path.`;
    ui.courseFacts.classList.remove('hidden');
    ui.prerequisite.textContent = detail.prerequisites || 'None listed in the catalog';
    ui.corequisite.textContent = detail.corequisites || 'None listed in the catalog';
  } else {
    const group = currentConcentration.electiveGroups.find(value => value.id === item.electiveGroupId);
    ui.detailType.textContent = item.kind === 'elective' ? 'Allowed elective choices' : 'Degree requirement';
    ui.detailName.textContent = item.label;
    ui.detailDescription.textContent = group?.description || item.description || 'The catalog defines this requirement by category or course level. Check the source page for advising details.';
    ui.courseFacts.classList.add('hidden');
    const choices = group?.options || item.options || [];
    ui.options.innerHTML = group?.groups?.length
      ? group.groups.map(choiceGroup => `<section class="option-group"><strong>${escapeHtml(choiceGroup.name)}</strong><p>${escapeHtml(choiceGroup.description)}</p><div>${choiceGroup.options.map(code => `<span class="option">${escapeHtml(code)}</span>`).join('')}</div></section>`).join('')
      : choices.length
      ? choices.map(code => `<span class="option">${escapeHtml(code)}</span>`).join('')
      : '<span class="option">See catalog criteria</span>';
  }
  ui.details.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

function fillConcentrations() {
  currentProgram = catalog.programs.find(program => program.id === ui.degree.value) || catalog.programs[0];
  if (!currentProgram) return;
  ui.concentration.innerHTML = currentProgram.concentrations.map(value => `<option value="${escapeHtml(value.id)}">${escapeHtml(value.name)}</option>`).join('');
  ui.concentration.disabled = currentProgram.concentrations.length < 2;
  ui.concentrationLabel.classList.toggle('hidden', currentProgram.concentrations.length < 2);
  renderPlan();
}

function showImportState(programName) {
  ui.title.textContent = `Importing ${programName}…`;
  ui.credits.textContent = 'Reading LSU catalog';
  ui.status.classList.remove('hidden');
  ui.status.innerHTML = '<span class="spinner" aria-hidden="true"></span><strong>Building this degree plan for the first time.</strong><br>Courses, prerequisites, and elective choices are being collected from LSU. This can take about a minute.';
  ui.flowchart.classList.add('hidden');
  ui.details.classList.remove('open');
  ui.concentrationLabel.classList.add('hidden');
  ui.source.classList.add('hidden');
}

function mergeScrape(result) {
  const position = catalog.programs.findIndex(program => program.id === result.program.id);
  if (position >= 0) catalog.programs[position] = result.program;
  else catalog.programs.push(result.program);
  Object.assign(catalog.courses, result.courses || {});
  const indexed = programIndex.find(program => program.id === result.program.id);
  if (indexed) indexed.cached = true;
}

function fillDegrees(selectedId) {
  programIndex.sort((left, right) => left.name.localeCompare(right.name, undefined, { sensitivity: 'base' }));
  ui.degree.innerHTML = programIndex.map(program => `<option value="${escapeHtml(program.id)}">${escapeHtml(program.name)}${program.cached ? '' : ' · import on selection'}</option>`).join('');
  if (selectedId && programIndex.some(program => program.id === selectedId)) {
    ui.degree.value = selectedId;
  }
}

async function selectProgram() {
  if (selectingProgram) return;
  const programId = ui.degree.value;
  const cached = catalog.programs.find(program => program.id === programId);
  if (cached) {
    fillConcentrations();
    return;
  }

  const selected = programIndex.find(program => program.id === programId);
  if (!selected) return;
  selectingProgram = true;
  ui.degree.disabled = true;
  ui.generate.disabled = true;
  showImportState(selected.name);
  try {
    const response = await fetch(`/api/programs/${encodeURIComponent(programId)}/scrape`, { method: 'POST' });
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || `Import failed (${response.status})`);
    mergeScrape(result);
    fillDegrees(programId);
    fillConcentrations();
  } catch (error) {
    ui.title.textContent = `Could not import ${selected.name}`;
    ui.credits.textContent = 'Try again';
    ui.status.classList.remove('hidden');
    ui.status.innerHTML = `<strong>The LSU catalog import did not finish.</strong><br>${escapeHtml(error.message)}`;
  } finally {
    selectingProgram = false;
    ui.degree.disabled = false;
    ui.generate.disabled = false;
  }
}

async function loadCatalog() {
  try {
    const catalogResponse = await fetch('catalog.json', { cache: 'no-store' });
    if (!catalogResponse.ok) throw new Error(`Catalog request failed (${catalogResponse.status})`);
    catalog = await catalogResponse.json();
    if (!catalog.programs?.length) throw new Error('The scrape did not contain any degree plans.');
    catalog.courses ||= {};

    try {
      const indexResponse = await fetch('/api/programs', { cache: 'no-store' });
      if (!indexResponse.ok) throw new Error('Program index unavailable');
      programIndex = (await indexResponse.json()).programs;
    } catch {
      programIndex = catalog.programs.map(program => ({
        id: program.id, name: program.name, college: program.college, department: program.department, cached: true
      }));
    }

    ui.catalogName.textContent = `${catalog.catalog.name} · catalog ${catalog.catalog.id}`;
    const initial = catalog.programs[0];
    fillDegrees(initial?.id);
    ui.degree.disabled = false;
    ui.generate.disabled = false;
    fillConcentrations();
  } catch (error) {
    ui.title.textContent = 'Catalog data is unavailable';
    ui.credits.textContent = 'Server unavailable';
    ui.status.innerHTML = `Could not load the DegreePath catalog.<br><small>${escapeHtml(error.message)}</small>`;
  }
}

ui.degree.addEventListener('change', selectProgram);
ui.concentration.addEventListener('change', renderPlan);
ui.generate.addEventListener('click', renderPlan);
document.querySelector('#close').addEventListener('click', () => ui.details.classList.remove('open'));
loadCatalog();
