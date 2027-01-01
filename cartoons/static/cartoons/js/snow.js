(() => {
    "use strict";
    const motion = matchMedia("(prefers-reduced-motion: reduce)");
    if (document.documentElement.dataset.siteTheme !== "default") return;

    const layer = document.createElement("div");
    layer.className = "snow-play";
    layer.setAttribute("aria-hidden", "true");
    const canvas = document.createElement("canvas");
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    layer.append(canvas);
    const protectedArea = "#afx-mount, panetix-player, .panetix-player, [data-px-fallback]";
    const floor = { cells: [] };
    const figures = new Set();
    const flakes = [];
    let holes = [], drag, previous, timer, frame;
    let width, height, lastLayout, lastPaint, start;
    const clamp = (x, min, max) => Math.max(min, Math.min(max, x));
    const random = list => list[Math.floor(Math.random() * list.length)];

    function measure(now) {
        width = document.documentElement.clientWidth;
        height = innerHeight;
        const scale = Math.min(devicePixelRatio, 2);
        if (canvas.width !== Math.round(width * scale) ||
            canvas.height !== Math.round(height * scale)) {
            canvas.width = Math.round(width * scale);
            canvas.height = Math.round(height * scale);
            ctx.setTransform(scale, 0, 0, scale, 0, 0);
        }
        holes = Array.from(document.querySelectorAll(protectedArea),
            el => el.getBoundingClientRect()).filter(r => r.width && r.height);
        const count = Math.max(1, Math.ceil(width / 18));
        floor.step = width / count;
        floor.cells.length = count;
        const elapsed = (now - (floor.time ?? start)) / 1000;
        for (let i = 0; i < count; i++) {
            const cell = floor.cells[i] ??= {
                depth: 0,
                max: 30 + 5 * Math.sin(i * .29) + 3 * Math.cos(i * .63) + Math.random() * 2
            };
            cell.depth = Math.min(cell.max, cell.depth + elapsed * cell.max / 220);
        }
        floor.time = now;
        floor.ready = false;
        lastLayout = now;
    }

    function handle(item, x, y, w, h, label) {
        const node = item.node ??= document.createElement("div");
        const bounds = [x, y, w, h, lastLayout].join(",");
        if (node.bounds !== bounds) {
            node.bounds = bounds;
            node.title = label;
            node.style.cssText = "left:" + x + "px;top:" + y + "px;width:" + w + "px;height:" + h + "px";
            node.style.pointerEvents = item !== floor && holes.some(r => x < r.right && x + w > r.left &&
                y < r.bottom && y + h > r.top) ? "none" : "auto";
        }
        node.item = item;
        if (!node.isConnected) layer.append(node);
        return node;
    }

    function drift() {
        const { cells, step } = floor;
        const peak = Math.max(...cells.map(c => c.depth));
        if (peak < .6) {
            floor.node?.remove();
            return;
        }
        ctx.beginPath();
        ctx.moveTo(0, height);
        ctx.lineTo(0, height - cells[0].depth);
        for (const [i, cell] of cells.entries()) {
            const next = cells[i + 1] ?? cell;
            ctx.quadraticCurveTo((i + .5) * step, height - cell.depth,
                (i + 1) * step, height - (cell.depth + next.depth) / 2);
        }
        ctx.lineTo(width, height);
        const ice = ctx.createLinearGradient(0, height - peak, 0, height);
        ice.addColorStop(0, "white");
        ice.addColorStop(.76, "#e5f7ff");
        ice.addColorStop(1, "#9acde8");
        ctx.fillStyle = ice;
        ctx.fill();
        if (floor.ready) return;
        const node = handle(floor, 0, height - peak, width, peak,
            "Проведи, чтобы стряхнуть. Тяни за снег, чтобы скатать ком.");
        const edge = cells.map((c, i) => {
            const x = i * step;
            const blocked = holes.some(r => r.left < x + step && r.right > x &&
                r.bottom > height - peak && r.top < height);
            return (x + step / 2) + "px " + (blocked ? peak : peak - c.depth) + "px";
        });
        node.style.clipPath = "polygon(0 100%," + edge.join(",") + ",100% 100%)";
        floor.ready = true;
    }

    function circle(x, y, r, color) {
        ctx.fillStyle = color;
        ctx.beginPath();
        ctx.arc(x, y, r, 0, Math.PI * 2);
        ctx.fill();
    }

    function drawFigure(f, now) {
        const age = Math.max(0, now - f.time);
        const melt = clamp((age - 120000) / 180000, 0, 1);
        const size = f.parts.length;
        const r = Math.sqrt(f.mass) * (1 - melt);
        const h = [0, 2, 3.45, 5.34][size] * r;
        f.x = clamp(f.x, r, width - r);
        f.y = clamp(f.y, h, height);
        if (melt && size === 3) {
            ctx.fillStyle = "#90dbff88";
            ctx.beginPath();
            ctx.ellipse(f.x, f.y, Math.sqrt(f.mass) * melt, 4, 0, 0, 7);
            ctx.fill();
        }
        if (!r) {
            f.node?.remove();
            if (size === 3) {
                ctx.fillStyle = "#ff8223";
                ctx.fillRect(f.x, f.y - 4, 11, 4);
            }
            if (age > 305000 || size < 3) figures.delete(f);
            return;
        }
        handle(f, f.x - r, f.y - h, 2 * r, h,
            "Перетащи или добавь ком. Резкий бросок разобьёт снеговика.");
        ctx.save();
        ctx.translate(f.x, f.y);
        ctx.scale(r, r);
        if (size === 3) {
            ctx.strokeStyle = "#804628";
            ctx.lineWidth = .09;
            for (const side of [-1, 1]) {
                ctx.beginPath();
                ctx.moveTo(0, -2.35);
                ctx.lineTo(side * 1.55, -f.arm);
                ctx.moveTo(side * 1.24, -(.47 + .8 * f.arm));
                ctx.lineTo(side * 1.22, -f.arm - .2);
                ctx.stroke();
            }
        }
        for (const [i, radius] of f.parts.entries()) {
            const y = [-1, -2.64, -4][i];
            const shade = ctx.createRadialGradient(-.25, y - .3, 0, 0, y, radius);
            shade.addColorStop(0, "#fff");
            shade.addColorStop(.72, "#e8f7ff");
            shade.addColorStop(1, "#92c5e1");
            circle(0, y, radius, shade);
        }
        if (size === 3) {
            for (const y of [-2.7, -2.3, -1.85]) circle(0, y, .085, "#293951");
            ctx.fillStyle = f.color;
            ctx.fillRect(-.65, -3.58, 1.3, .25);
            ctx.fillRect(.3, -3.4, .26, .8);
            ctx.save();
            ctx.translate(0, -4.42);
            ctx.rotate(-.08);
            ctx.fillStyle = f.hat;
            ctx.beginPath();
            ctx.moveTo(-.59, 0);
            ctx.bezierCurveTo(-.58, -.84, .46, -.86, .59, 0);
            ctx.closePath();
            ctx.fill();
            ctx.strokeStyle = "#ffffff55";
            ctx.lineWidth = .035;
            for (const x of [-.4, -.2, 0, .2, .4]) {
                ctx.beginPath();
                ctx.moveTo(x, 0);
                ctx.quadraticCurveTo(x * .92, -.33, x * .45, -.51);
                ctx.stroke();
            }
            ctx.beginPath();
            ctx.roundRect(-.67, -.12, 1.34, .21, .09);
            ctx.fillStyle = f.hat;
            ctx.fill();
            ctx.fillStyle = "#ffffff44";
            ctx.fill();
            circle(.04, -.69, .18, "#fffaf1");
            ctx.restore();
            const gaze = clamp(((previous?.x ?? f.x) - f.x) / 900, -.055, .055);
            if ((now + f.phase) % 4400 > 140) {
                for (const x of [-f.eye, f.eye]) circle(x + gaze, -4.15, .076, "#20364b");
            }
            for (let i = -2; i <= 2; i++) {
                circle(i * .12, -3.75 + (melt ? 1 : -1) * i * i * .023, .04, "#26384d");
            }
            ctx.beginPath();
            ctx.moveTo(0, -4.08);
            ctx.lineTo(.53, -3.96);
            ctx.lineTo(0, -3.91);
            ctx.fillStyle = "#ff8122";
            ctx.fill();
        }
        ctx.restore();
    }

    function scatter(x, y, amount) {
        while (amount > 0) {
            const mass = Math.min(amount, 4);
            flakes.push({ x, y, mass, vx: Math.random() * 150 - 75, vy: -130 });
            amount -= mass;
        }
    }

    function fall(dt) {
        for (let i = flakes.length - 1; i >= 0; i--) {
            const p = flakes[i];
            p.x = clamp(p.x + p.vx * dt, 0, width - .01);
            p.vy += 600 * dt;
            p.y += p.vy * dt;
            if (p.y >= height) flakes.splice(i, 1);
            else circle(p.x, p.y, Math.sqrt(p.mass), "white");
        }
    }

    function paint() {
        const now = performance.now();
        clearTimeout(timer);
        cancelAnimationFrame(frame);
        if (!layer.isConnected || document.hidden) return;
        if (!lastLayout || now - lastLayout >= 1000) measure(now);
        ctx.clearRect(0, 0, width, height);
        drift();
        fall(Math.min(.05, (now - lastPaint) / 1000));
        for (const f of figures) drawFigure(f, now);
        for (const rect of holes) ctx.clearRect(rect.x, rect.y, rect.width, rect.height);
        lastPaint = now;
        if (flakes.length || drag) frame = requestAnimationFrame(paint);
        else timer = setTimeout(paint, figures.size ? 100 : 1000);
    }

    function refresh() {
        lastLayout = 0;
        cancelAnimationFrame(frame);
        frame = requestAnimationFrame(paint);
    }

    function collect(x, y, ball) {
        if (y < height - 50 || y > height || holes.some(r =>
            x >= r.left && x <= r.right && y >= r.top && y <= r.bottom)) return;
        const { cells, step } = floor;
        const center = Math.floor(x / step);
        for (let i = Math.max(0, center - 1); i <= Math.min(center + 1, cells.length - 1); i++) {
            const c = cells[i];
            if (c.depth < .5 || y < height - c.depth - 6) continue;
            if (ball) ball.mass = Math.min(1156, ball.mass + 12 * c.depth);
            else scatter((i + .5) * step, height - c.depth, c.depth);
            c.depth = 0;
            floor.ready = false;
        }
    }

    const colors = ["#de3757", "#227cc8", "#149680", "#894bbb", "#eb9821"];
    layer.addEventListener("pointerdown", e => {
        if (drag || !e.isPrimary || e.button !== 0 || !e.target.item) return;
        const x = e.clientX, y = e.clientY;
        let ball = e.target.item;
        const fresh = !!ball.cells;
        if (fresh) {
            ball = { x, y, mass: 0, parts: [1], hat: random(colors), color: random(colors),
                eye: .18 + Math.random() * .1, arm: 2.6 + Math.random(), phase: Math.random() * 4400 };
            collect(x, y, ball);
            if (!ball.mass) return;
            figures.add(ball);
        }
        ball.time = performance.now();
        drag = { ball, fresh, x, y, dx: ball.x - x, dy: ball.y - y, id: e.pointerId,
            originX: ball.x, originY: ball.y, time: e.timeStamp, speed: 0 };
        previous = { x, y, time: e.timeStamp };
        layer.setPointerCapture(e.pointerId);
        e.preventDefault();
        paint();
    });

    function move(e) {
        if (!layer.isConnected || !e.isPrimary) return;
        const x = e.clientX, y = e.clientY;
        const distance = previous ? Math.hypot(x - previous.x, y - previous.y) : 0;
        const speed = distance / Math.max(1, e.timeStamp - previous?.time);
        if (drag && drag.id === e.pointerId) {
            const b = drag.ball;
            b.x = x + drag.dx;
            b.y = y + drag.dy;
            b.time = performance.now();
            drag.speed = speed;
            if (b.parts.length === 1) collect(x, y, b);
        } else if (!drag && !e.buttons && e.pointerType === "mouse" && speed > .95 && distance < 240 &&
            Math.abs(x - previous.x) > Math.abs(y - previous.y) &&
            !e.target.closest?.(protectedArea)) {
            const steps = Math.min(40, Math.ceil(distance / 10));
            for (let i = 1; i <= steps; i++) {
                collect(previous.x + (x - previous.x) * i / steps,
                    previous.y + (y - previous.y) * i / steps);
            }
            if (flakes.length) paint();
        }
        previous = { x, y, time: e.timeStamp };
    }

    function release(e) {
        if (drag?.id !== e.pointerId) return;
        const { ball, fresh, speed, time, x, y, originX, originY } = drag;
        drag = null;
        const radius = Math.sqrt(ball.mass);
        if (holes.some(r => ball.x + radius > r.left && ball.x - radius < r.right &&
            ball.y > r.top && ball.y - 2 * radius * ball.parts.length < r.bottom)) {
            ball.x = originX;
            ball.y = originY;
            paint();
            return;
        }
        const dx = Math.abs(e.clientX - x);
        const flick = e.type === "pointerup" && (fresh ?
            e.pointerType === "touch" && dx > 32 && dx > Math.abs(e.clientY - y) * 2 &&
                e.timeStamp - time < 250 :
            ball.parts.length === 3 && speed > 1.65 && e.timeStamp - previous.time < 60);
        let remove = flick;
        if (flick) scatter(ball.x, ball.y - 10, ball.mass / 12);
        else if (ball.parts.length === 1 && e.type === "pointerup") {
            for (const other of figures) {
                if (other === ball || !other.node?.isConnected) continue;
                const r = other.node.getBoundingClientRect();
                if (Math.abs(other.x - ball.x) > r.width / 2 + 12 ||
                    ball.y < r.top - 30 || ball.y > r.bottom + 12) continue;
                if (other.parts.length < 3) other.parts.push(other.parts.length === 1 ? .81 : .65);
                other.mass = Math.min(1156, Math.max(other.mass, ball.mass) +
                    Math.min(other.mass, ball.mass) * .25);
                other.time = performance.now();
                remove = true;
                break;
            }
        }
        if (remove) {
            figures.delete(ball);
            ball.node?.remove();
        }
        paint();
    }

    function toggle() {
        if (motion.matches) {
            layer.remove();
            clearTimeout(timer);
            cancelAnimationFrame(frame);
            drag = previous = null;
            return;
        }
        document.body.append(layer);
        start = lastPaint = performance.now();
        refresh();
    }
    motion.addEventListener("change", toggle);
    document.addEventListener("pointermove", move, { passive: true });
    for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) {
        layer.addEventListener(type, release);
    }
    if (document.querySelector(protectedArea)) window.addEventListener("scroll", refresh, true);
    window.addEventListener("resize", refresh);
    document.addEventListener("visibilitychange", refresh);
    toggle();
})();
