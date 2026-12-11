// The year in music, told like a story: full-screen slides that move on by
// themselves. Tap to go on, the left edge to go back, hold to pause.
(() => {
  'use strict';
  const stage = document.querySelector('.stage');
  const slides = [...stage.querySelectorAll('.slide')];
  const still = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const segments = slides.map(() => stage.querySelector('.progress').appendChild(document.createElement('i')));
  document.documentElement.classList.add('js');

  let at = -1, spent = 0, before = 0, held = false, pressed = null;

  // -- sound ---------------------------------------------------------------
  const sound = new Audio();
  const speaker = stage.querySelector('.sound');
  let playing = '';
  sound.loop = true;
  speaker.hidden = !slides.some(slide => slide.dataset.clip);

  function listen(clip) {
    if (!clip || clip === playing) return;
    playing = clip;
    sound.src = `/clip/${clip}`;
    sound.play().catch(() => { playing = ''; });
  }

  function mute() {
    sound.muted = !sound.muted;
    speaker.textContent = sound.muted ? '🔇' : '🔊';
    speaker.setAttribute('aria-pressed', sound.muted);
    speaker.setAttribute('aria-label', sound.muted ? 'Unmute' : 'Mute');
  }

  // -- the slides ------------------------------------------------------------
  function countUp(slide) {
    for (const number of slide.querySelectorAll('[data-count]')) {
      const to = Number(number.dataset.count), from = performance.now();
      if (still) continue;
      const step = now => {
        const share = Math.min(1, Math.max(0, now - from - 400) / 1700);
        number.textContent = Math.round(to * (1 - (1 - share) ** 4)).toLocaleString('en');
        if (share < 1) requestAnimationFrame(step);
      };
      requestAnimationFrame(step);
    }
  }

  function show(n) {
    n = Math.max(0, Math.min(slides.length - 1, n));
    if (n === at) return;
    at = n;
    spent = 0;
    slides.forEach((slide, k) => { slide.classList.toggle('on', k === n); slide.toggleAttribute('inert', k !== n); });
    stage.style.setProperty('--now', getComputedStyle(slides[n]).color);
    segments.forEach((segment, k) => segment.style.setProperty('--full', k < n ? 1 : 0));
    if (n > 0) listen(slides[n].dataset.clip);
    countUp(slides[n]);
  }

  function tick(now) {
    const hold = Number(slides[at].dataset.hold ?? 7500);
    if (!held && !document.hidden && hold) {
      spent += Math.min(now - before, 100);
      segments[at].style.setProperty('--full', Math.min(1, spent / hold));
      if (spent >= hold) show(at + 1);
    }
    before = now;
    requestAnimationFrame(tick);
  }

  // -- fingers and keys --------------------------------------------------------
  stage.addEventListener('pointerdown', event => {
    if (event.target.closest('button')) return;
    pressed = { x: event.clientX, when: performance.now() };
    held = true;
  });
  addEventListener('pointerup', event => {
    held = false;
    if (!pressed) return;
    const moved = event.clientX - pressed.x, box = stage.getBoundingClientRect();
    const quick = performance.now() - pressed.when < 350;
    pressed = null;
    if (Math.abs(moved) > 40) show(at + (moved < 0 ? 1 : -1));
    else if (quick) show(at + (event.clientX - box.left < box.width * 0.3 ? -1 : 1));
  });
  addEventListener('pointercancel', () => { held = false; pressed = null; });
  stage.addEventListener('contextmenu', event => event.preventDefault());
  addEventListener('keydown', event => {
    if (event.key === 'ArrowRight') show(at + 1);
    else if (event.key === 'ArrowLeft') show(at - 1);
    else if (event.key === 'm') mute();
  });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) sound.pause();
    else if (playing) sound.play().catch(() => {});
  });
  stage.querySelector('.next').addEventListener('click', () => show(1));
  stage.querySelector('.again').addEventListener('click', () => show(1));
  speaker.addEventListener('click', mute);

  // -- the picture to share ------------------------------------------------------
  function picture() {
    const poster = document.getElementById('poster'), canvas = document.createElement('canvas');
    const draw = canvas.getContext('2d'), face = poster.querySelector('img');
    const font = size => `900 ${size}px "SF Pro Display", -apple-system, system-ui, "Segoe UI", Roboto, sans-serif`;
    canvas.width = 1080;
    canvas.height = 1920;
    const ground = draw.createLinearGradient(0, 0, 700, 1920);
    ground.addColorStop(0, '#6a35ff');
    ground.addColorStop(1, '#d81f8f');
    draw.fillStyle = ground;
    draw.fillRect(0, 0, 1080, 1920);
    const write = (text, x, y, size, width, soft) => {
      draw.font = font(size);
      draw.fillStyle = soft ? 'rgba(255,255,255,.85)' : '#fff';
      let shown = text;
      while (shown.length > 1 && draw.measureText(shown).width > width) shown = shown.slice(0, -2).trimEnd() + '…';
      draw.fillText(shown, x, y);
    };
    if (face) draw.drawImage(face, 90, 130, 620, 620);
    write(poster.dataset.name, 90, 860, 46, 900, true);
    write(`My ${poster.dataset.year} in music`, 90, 950, 88, 900);
    [['Top artists', '.artists', 90], ['Top songs', '.songs', 560]].forEach(([title, list, x]) => {
      write(title, x, 1070, 38, 430, true);
      [...poster.querySelectorAll(`${list} li`)].forEach((item, k) => write(`${k + 1}  ${item.textContent}`, x, 1135 + k * 62, 42, 430));
    });
    write('Minutes', 90, 1545, 38, 430, true);
    write(poster.dataset.minutes, 90, 1640, 88, 430);
    write('I was', 560, 1545, 38, 430, true);
    let size = 52;
    for (draw.font = font(size); size > 30 && draw.measureText(poster.dataset.kind).width > 430; size -= 2) draw.font = font(size - 2);
    write(poster.dataset.kind, 560, 1625, size, 430);
    return new Promise(done => canvas.toBlob(done, 'image/png'));
  }

  stage.querySelector('.save').addEventListener('click', async () => {
    const blob = await picture(), name = `${document.getElementById('poster').dataset.year}-in-music.png`;
    const file = new File([blob], name, { type: 'image/png' });
    if (navigator.canShare && navigator.canShare({ files: [file] })) {
      await navigator.share({ files: [file] }).catch(() => {});
      return;
    }
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    link.download = name;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 10000);
  });

  show(0);
  before = performance.now();
  requestAnimationFrame(tick);
})();
