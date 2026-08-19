/* 3D knowledge graph.
 *
 * Python owns the data (notes, @mentions, nodes, edges); this file only does
 * layout, rendering and mouse interaction.
 */
(function () {
  'use strict';

  // ---------------------------------------------------------------- config
  var BG = 0x18181b;
  // Colours are linear: the renderer converts them to sRGB on output.
  var NODE_COLOR = [0.52, 0.52, 0.56];
  var NODE_SELECTED = [1.0, 1.0, 1.0];
  var NODE_NEIGHBOUR = [0.72, 0.72, 0.76];
  var EDGE_COLOR = [0.045, 0.045, 0.055];
  var EDGE_ACTIVE = [0.13, 0.13, 0.15];
  var NODE_BASE_SIZE = 0.5;
  var NODE_DEGREE_SIZE = 0.055;
  var NODE_SELECTED_SCALE = 1.35;

  // Same colour as the note text.
  var LABEL_COLOR = '#c4c4cc';
  var LABEL_SELECTED_COLOR = '#fafafa';
  // Labels are sized from the dot they belong to, so zooming scales both the
  // same way. LABEL_SIZE is the text size at the dot's default screen size.
  var LABEL_SIZE = 15;  // matches the navbar text
  var LABEL_FAMILY = '"Inter", "Segoe UI", sans-serif';
  var LABEL_REFERENCE_DOT = 9;  // px: dot diameter the base size is tuned for
  var LABEL_MIN = 5;            // below this the text is unreadable anyway
  var LABEL_MAX = 15;           // never larger than the interface text
  var DOT_MIN_PX = 1.5;         // same clamp as the point shader
  var DOT_MAX_PX = 34;
  var MAX_LABELS = 140;

  var REPULSION = 170;      // charge, force = REPULSION / d^2
  var SPRING_K = 0.065;     // edge stiffness
  var REST_LENGTH = 16;     // preferred edge length
  var GRAVITY = 0.065;      // pull towards the centre, keeps loose notes close
  var AUTO_ROTATE = 0.0009; // radians per frame, slow idle spin
  var DAMPING = 0.86;
  var ALPHA_DECAY = 0.986;
  var ALPHA_MIN = 0.012;    // below this the simulation stops completely
  var MAX_SPEED = 14;
  var THETA2 = 0.7 * 0.7;   // Barnes-Hut opening angle, squared
  var WARMUP_TICKS = 70;

  // ----------------------------------------------------------------- state
  var canvas = document.getElementById('graph');
  var labelCanvas = document.getElementById('labels');
  var labelCtx = labelCanvas.getContext('2d');
  var renderer, scene, camera, raycaster;
  var points = null, lines = null;

  var ids = [];             // node index -> id
  var indexOf = {};         // id -> node index
  var titles = [];
  var degrees = [];
  var edges = [];           // flat pairs of node indices
  var neighbours = [];      // node index -> array of node indices

  var positions = new Float32Array(0);
  var velocities = new Float32Array(0);
  var nodeColors = new Float32Array(0);
  var nodeSizes = new Float32Array(0);
  var edgePositions = new Float32Array(0);
  var edgeColors = new Float32Array(0);

  var savedPositions = {};  // id -> [x, y, z], keeps layout stable on refresh
  var selectedIndex = -1;
  var selectedNeighbours = {};
  var alpha = 0;
  var initialLayout = false;  // only the first layout reframes the camera
  var ticksSinceGraph = 0;
  var userMovedCamera = false;
  var needsRender = true;
  var bridge = null;

  // camera orbit state
  var target = new THREE.Vector3(0, 0, 0);
  var spherical = { radius: 160, phi: Math.PI / 2.2, theta: 0.6 };

  // ------------------------------------------------------------- three.js
  function initThree() {
    renderer = new THREE.WebGLRenderer({
      canvas: canvas,
      antialias: true,
      alpha: false
    });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setClearColor(BG, 1);

    scene = new THREE.Scene();
    camera = new THREE.PerspectiveCamera(50, 1, 0.5, 20000);
    raycaster = new THREE.Raycaster();
    raycaster.params.Points.threshold = 2;

    var pointMaterial = new THREE.ShaderMaterial({
      uniforms: { uScale: { value: 800 } },
      vertexShader: [
        'attribute float size;',
        'attribute vec3 color;',
        'varying vec3 vColor;',
        'uniform float uScale;',
        'void main() {',
        '  vColor = color;',
        '  vec4 mv = modelViewMatrix * vec4(position, 1.0);',
        '  gl_PointSize = clamp(size * uScale / max(-mv.z, 0.001), 1.5, 34.0);',
        '  gl_Position = projectionMatrix * mv;',
        '}'
      ].join('\n'),
      fragmentShader: [
        'varying vec3 vColor;',
        'void main() {',
        '  vec2 d = gl_PointCoord - vec2(0.5);',
        '  float r = length(d);',
        '  if (r > 0.5) discard;',
        '  float a = smoothstep(0.5, 0.42, r);',
        '  gl_FragColor = vec4(vColor, a);',
        '}'
      ].join('\n'),
      transparent: true,
      depthWrite: true
    });

    var lineMaterial = new THREE.LineBasicMaterial({
      vertexColors: true,
      transparent: true,
      opacity: 0.95
    });

    points = new THREE.Points(new THREE.BufferGeometry(), pointMaterial);
    points.frustumCulled = false;
    scene.add(points);

    lines = new THREE.LineSegments(new THREE.BufferGeometry(), lineMaterial);
    lines.frustumCulled = false;
    scene.add(lines);

    resize();
    window.addEventListener('resize', resize);
  }

  function resize() {
    var w = canvas.clientWidth || window.innerWidth;
    var h = canvas.clientHeight || window.innerHeight;
    renderer.setSize(w, h, false);
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    labelCanvas.width = Math.round(w * dpr);
    labelCanvas.height = Math.round(h * dpr);
    labelCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
    camera.aspect = w / Math.max(h, 1);
    camera.updateProjectionMatrix();
    var pr = renderer.getPixelRatio();
    points.material.uniforms.uScale.value =
      (h * pr) / Math.tan((camera.fov * Math.PI) / 360);
    needsRender = true;
  }

  // ----------------------------------------------------------- graph data
  function setGraph(data) {
    var i;
    var nodes = (data && data.nodes) || [];
    var links = (data && data.edges) || [];

    var previousIds = ids;
    for (i = 0; i < previousIds.length; i++) {
      savedPositions[previousIds[i]] = [
        positions[i * 3], positions[i * 3 + 1], positions[i * 3 + 2]
      ];
    }

    ids = [];
    titles = [];
    degrees = [];
    indexOf = {};
    for (i = 0; i < nodes.length; i++) {
      ids.push(nodes[i].id);
      titles.push(nodes[i].title || nodes[i].id);
      degrees.push(nodes[i].degree || 0);
      indexOf[nodes[i].id] = i;
    }

    var previousSet = {};
    for (i = 0; i < previousIds.length; i++) previousSet[previousIds[i]] = true;
    var gone = [];
    var fresh = [];
    for (i = 0; i < previousIds.length; i++) {
      if (indexOf[previousIds[i]] === undefined) gone.push(previousIds[i]);
    }
    for (i = 0; i < ids.length; i++) {
      if (!previousSet[ids[i]]) fresh.push(ids[i]);
    }

    // Typing a title renames a node on every autosave; when exactly one id is
    // swapped for another, the new one inherits the old position so the node
    // stays put instead of flying in from somewhere else.
    if (gone.length === 1 && fresh.length === 1 && savedPositions[gone[0]]) {
      savedPositions[fresh[0]] = savedPositions[gone[0]];
    }

    // Only nodes without a remembered position need the layout to move.
    var placing = 0;
    for (i = 0; i < ids.length; i++) {
      if (!savedPositions[ids[i]]) placing++;
    }

    var n = ids.length;
    positions = new Float32Array(n * 3);
    velocities = new Float32Array(n * 3);
    nodeColors = new Float32Array(n * 3);
    nodeSizes = new Float32Array(n);

    var radius = 14 * Math.cbrt(Math.max(n, 1));
    for (i = 0; i < n; i++) {
      var saved = savedPositions[ids[i]];
      if (saved) {
        positions[i * 3] = saved[0];
        positions[i * 3 + 1] = saved[1];
        positions[i * 3 + 2] = saved[2];
      } else {
        // deterministic spread on a sphere, so a fresh layout looks the same twice
        var t = (i + 1) * 2.399963229728653;   // golden angle
        var u = ((i + 0.5) / Math.max(n, 1)) * 2 - 1;
        var s = Math.sqrt(Math.max(1 - u * u, 0));
        var jitter = 0.55 + 0.45 * fract(Math.sin(i * 12.9898) * 43758.5453);
        positions[i * 3] = Math.cos(t) * s * radius * jitter;
        positions[i * 3 + 1] = u * radius * jitter;
        positions[i * 3 + 2] = Math.sin(t) * s * radius * jitter;
      }
      nodeSizes[i] = NODE_BASE_SIZE + Math.min(degrees[i], 12) * NODE_DEGREE_SIZE;
    }

    edges = [];
    neighbours = [];
    for (i = 0; i < n; i++) neighbours.push([]);
    for (i = 0; i < links.length; i++) {
      var a = indexOf[links[i].source];
      var b = indexOf[links[i].target];
      if (a === undefined || b === undefined || a === b) continue;
      edges.push(a, b);
      neighbours[a].push(b);
      neighbours[b].push(a);
    }
    var edgeCount = edges.length / 2;
    edgePositions = new Float32Array(edgeCount * 6);
    edgeColors = new Float32Array(edgeCount * 6);

    points.geometry.dispose();
    var pg = new THREE.BufferGeometry();
    pg.setAttribute('position', new THREE.BufferAttribute(positions, 3));
    pg.setAttribute('color', new THREE.BufferAttribute(nodeColors, 3));
    pg.setAttribute('size', new THREE.BufferAttribute(nodeSizes, 1));
    points.geometry = pg;

    lines.geometry.dispose();
    var lg = new THREE.BufferGeometry();
    lg.setAttribute('position', new THREE.BufferAttribute(edgePositions, 3));
    lg.setAttribute('color', new THREE.BufferAttribute(edgeColors, 3));
    lines.geometry = lg;

    if (selectedIndex >= 0) selectedIndex = -1;
    if (currentSelection && indexOf[currentSelection] !== undefined) {
      selectedIndex = indexOf[currentSelection];
    }

    // The very first graph is laid out and framed from scratch. After that the
    // layout is only disturbed when something actually needs a place: a new
    // node has to settle, while deleting one just drops it and its edges and
    // leaves every other node exactly where it was.
    ticksSinceGraph = 0;
    // Only the very first graph may reframe the camera, and it loses that
    // right as soon as any later update arrives.
    initialLayout = previousIds.length === 0 && n > 0;
    if (initialLayout) {
      alpha = 1;
      userMovedCamera = false;
      for (i = 0; i < WARMUP_TICKS && alpha > ALPHA_MIN; i++) tick();
      fitCamera();
    } else if (placing > 0) {
      alpha = 0.6;
    } else if (gone.length > 0) {
      alpha = 0;
    } else {
      alpha = 0.35;  // same nodes, different links
    }
    applyColors();
    syncGeometry();
    needsRender = true;
  }

  function fract(x) { return x - Math.floor(x); }

  // ------------------------------------------------------ force simulation
  function tick() {
    var n = ids.length;
    if (n === 0) { alpha = 0; return; }
    var i;

    if (n > 1) applyRepulsion(n);

    // springs
    for (i = 0; i < edges.length; i += 2) {
      var a = edges[i] * 3;
      var b = edges[i + 1] * 3;
      var dx = positions[b] - positions[a];
      var dy = positions[b + 1] - positions[a + 1];
      var dz = positions[b + 2] - positions[a + 2];
      var d = Math.sqrt(dx * dx + dy * dy + dz * dz) || 0.001;
      var f = ((d - REST_LENGTH) * SPRING_K * alpha) / d;
      velocities[a] += dx * f;
      velocities[a + 1] += dy * f;
      velocities[a + 2] += dz * f;
      velocities[b] -= dx * f;
      velocities[b + 1] -= dy * f;
      velocities[b + 2] -= dz * f;
    }

    // gravity towards the origin + integration
    for (i = 0; i < n; i++) {
      var k = i * 3;
      velocities[k] -= positions[k] * GRAVITY * alpha;
      velocities[k + 1] -= positions[k + 1] * GRAVITY * alpha;
      velocities[k + 2] -= positions[k + 2] * GRAVITY * alpha;

      velocities[k] *= DAMPING;
      velocities[k + 1] *= DAMPING;
      velocities[k + 2] *= DAMPING;

      var speed = Math.sqrt(
        velocities[k] * velocities[k] +
        velocities[k + 1] * velocities[k + 1] +
        velocities[k + 2] * velocities[k + 2]
      );
      if (speed > MAX_SPEED) {
        var scale = MAX_SPEED / speed;
        velocities[k] *= scale;
        velocities[k + 1] *= scale;
        velocities[k + 2] *= scale;
      }

      positions[k] += velocities[k];
      positions[k + 1] += velocities[k + 1];
      positions[k + 2] += velocities[k + 2];
    }

    alpha *= ALPHA_DECAY;
    if (alpha < ALPHA_MIN) alpha = 0;
    ticksSinceGraph++;
  }

  // Barnes-Hut octree: keeps repulsion at O(n log n) for large vaults.
  var octreeRoot = null;
  var forceX = 0, forceY = 0, forceZ = 0, forceIndex = -1;

  function cell(x, y, z, h) {
    return { x: x, y: y, z: z, h: h, mass: 0, cx: 0, cy: 0, cz: 0, children: null, index: -1 };
  }

  function applyRepulsion(n) {
    var i, k;
    var minX = Infinity, minY = Infinity, minZ = Infinity;
    var maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;
    for (i = 0; i < n; i++) {
      k = i * 3;
      if (positions[k] < minX) minX = positions[k];
      if (positions[k] > maxX) maxX = positions[k];
      if (positions[k + 1] < minY) minY = positions[k + 1];
      if (positions[k + 1] > maxY) maxY = positions[k + 1];
      if (positions[k + 2] < minZ) minZ = positions[k + 2];
      if (positions[k + 2] > maxZ) maxZ = positions[k + 2];
    }
    var half = Math.max(maxX - minX, maxY - minY, maxZ - minZ) * 0.5 + 1;
    octreeRoot = cell((minX + maxX) * 0.5, (minY + maxY) * 0.5, (minZ + maxZ) * 0.5, half);
    for (i = 0; i < n; i++) {
      k = i * 3;
      insert(octreeRoot, i, positions[k], positions[k + 1], positions[k + 2], 0);
    }
    for (i = 0; i < n; i++) {
      k = i * 3;
      forceX = 0; forceY = 0; forceZ = 0; forceIndex = i;
      accumulate(octreeRoot, positions[k], positions[k + 1], positions[k + 2]);
      velocities[k] += forceX * alpha;
      velocities[k + 1] += forceY * alpha;
      velocities[k + 2] += forceZ * alpha;
    }
  }

  function insert(c, i, px, py, pz, depth) {
    if (c.mass === 0 && c.children === null) {
      c.index = i; c.mass = 1; c.cx = px; c.cy = py; c.cz = pz;
      return;
    }
    if (depth >= 22) {
      c.cx = (c.cx * c.mass + px) / (c.mass + 1);
      c.cy = (c.cy * c.mass + py) / (c.mass + 1);
      c.cz = (c.cz * c.mass + pz) / (c.mass + 1);
      c.mass += 1;
      c.index = -1;
      return;
    }
    if (c.children === null) {
      var existing = c.index;
      c.children = [null, null, null, null, null, null, null, null];
      c.index = -1;
      var e = existing * 3;
      pushChild(c, existing, positions[e], positions[e + 1], positions[e + 2], depth);
    }
    c.cx = (c.cx * c.mass + px) / (c.mass + 1);
    c.cy = (c.cy * c.mass + py) / (c.mass + 1);
    c.cz = (c.cz * c.mass + pz) / (c.mass + 1);
    c.mass += 1;
    pushChild(c, i, px, py, pz, depth);
  }

  function pushChild(c, i, px, py, pz, depth) {
    var oct = (px > c.x ? 1 : 0) | (py > c.y ? 2 : 0) | (pz > c.z ? 4 : 0);
    var child = c.children[oct];
    if (!child) {
      var h = c.h * 0.5;
      child = cell(
        c.x + ((oct & 1) ? h : -h),
        c.y + ((oct & 2) ? h : -h),
        c.z + ((oct & 4) ? h : -h),
        h
      );
      c.children[oct] = child;
    }
    insert(child, i, px, py, pz, depth + 1);
  }

  function accumulate(c, px, py, pz) {
    if (c === null || c.mass === 0) return;
    if (c.index === forceIndex && c.children === null) return;

    var dx = c.cx - px;
    var dy = c.cy - py;
    var dz = c.cz - pz;
    var d2 = dx * dx + dy * dy + dz * dz;

    if (c.children === null || (c.h * c.h * 4) < THETA2 * d2) {
      if (d2 < 0.01) {
        // coincident nodes: push apart deterministically
        var s = forceIndex * 0.7548776662;
        forceX += Math.cos(s * 12.9898) * 0.6;
        forceY += Math.sin(s * 78.233) * 0.6;
        forceZ += Math.cos(s * 39.425) * 0.6;
        return;
      }
      var d = Math.sqrt(d2);
      var f = (REPULSION * c.mass) / (d2 * d);
      forceX -= dx * f;
      forceY -= dy * f;
      forceZ -= dz * f;
      return;
    }
    for (var i = 0; i < 8; i++) accumulate(c.children[i], px, py, pz);
  }

  // ------------------------------------------------------------- rendering
  function syncGeometry() {
    points.geometry.attributes.position.needsUpdate = true;
    for (var i = 0, e = 0; i < edges.length; i += 2, e += 6) {
      var a = edges[i] * 3;
      var b = edges[i + 1] * 3;
      edgePositions[e] = positions[a];
      edgePositions[e + 1] = positions[a + 1];
      edgePositions[e + 2] = positions[a + 2];
      edgePositions[e + 3] = positions[b];
      edgePositions[e + 4] = positions[b + 1];
      edgePositions[e + 5] = positions[b + 2];
    }
    if (lines.geometry.attributes.position) {
      lines.geometry.attributes.position.needsUpdate = true;
    }
  }

  function applyColors() {
    var i;
    selectedNeighbours = {};
    if (selectedIndex >= 0 && neighbours[selectedIndex]) {
      for (i = 0; i < neighbours[selectedIndex].length; i++) {
        selectedNeighbours[neighbours[selectedIndex][i]] = true;
      }
    }
    for (i = 0; i < ids.length; i++) {
      var c = NODE_COLOR;
      if (i === selectedIndex) c = NODE_SELECTED;
      else if (selectedNeighbours[i]) c = NODE_NEIGHBOUR;
      nodeColors[i * 3] = c[0];
      nodeColors[i * 3 + 1] = c[1];
      nodeColors[i * 3 + 2] = c[2];
      nodeSizes[i] = (NODE_BASE_SIZE + Math.min(degrees[i], 12) * NODE_DEGREE_SIZE) *
        (i === selectedIndex ? NODE_SELECTED_SCALE : 1.0);
    }
    for (i = 0; i < edges.length / 2; i++) {
      var active = selectedIndex >= 0 &&
        (edges[i * 2] === selectedIndex || edges[i * 2 + 1] === selectedIndex);
      var ec = active ? EDGE_ACTIVE : EDGE_COLOR;
      for (var v = 0; v < 2; v++) {
        edgeColors[i * 6 + v * 3] = ec[0];
        edgeColors[i * 6 + v * 3 + 1] = ec[1];
        edgeColors[i * 6 + v * 3 + 2] = ec[2];
      }
    }
    if (points.geometry.attributes.color) {
      points.geometry.attributes.color.needsUpdate = true;
      points.geometry.attributes.size.needsUpdate = true;
    }
    if (lines.geometry.attributes.color) {
      lines.geometry.attributes.color.needsUpdate = true;
    }
    needsRender = true;
  }

  function fitCamera() {
    var n = ids.length;
    if (n === 0) {
      target.set(0, 0, 0);
      spherical.radius = 160;
      return;
    }
    var cx = 0, cy = 0, cz = 0, i;
    for (i = 0; i < n; i++) {
      cx += positions[i * 3];
      cy += positions[i * 3 + 1];
      cz += positions[i * 3 + 2];
    }
    cx /= n; cy /= n; cz /= n;
    var maxDist = 0;
    for (i = 0; i < n; i++) {
      var dx = positions[i * 3] - cx;
      var dy = positions[i * 3 + 1] - cy;
      var dz = positions[i * 3 + 2] - cz;
      var d = dx * dx + dy * dy + dz * dz;
      if (d > maxDist) maxDist = d;
    }
    var radius = Math.max(Math.sqrt(maxDist), 12);
    target.set(cx, cy, cz);
    spherical.radius = (radius / Math.sin((camera.fov * Math.PI) / 360)) * 1.15;
    needsRender = true;
  }

  function updateCamera() {
    var sinPhi = Math.sin(spherical.phi);
    camera.position.set(
      target.x + spherical.radius * sinPhi * Math.sin(spherical.theta),
      target.y + spherical.radius * Math.cos(spherical.phi),
      target.z + spherical.radius * sinPhi * Math.cos(spherical.theta)
    );
    camera.lookAt(target);
    raycaster.params.Points.threshold = spherical.radius * 0.018;
  }

  // Node titles, drawn on a 2D overlay: one canvas instead of one 3D object
  // per label, and overlapping titles are skipped so the view stays readable.
  var projected = new THREE.Vector3();
  var labelQueue = [];
  var lastLabelSizes = {};  // id -> what was actually drawn, for debugging

  function drawLabels() {
    var w = canvas.clientWidth || window.innerWidth;
    var h = canvas.clientHeight || window.innerHeight;
    labelCtx.clearRect(0, 0, w, h);
    var n = ids.length;
    if (n === 0) return;

    labelQueue.length = 0;
    for (var i = 0; i < n; i++) {
      projected.set(positions[i * 3], positions[i * 3 + 1], positions[i * 3 + 2]);
      projected.project(camera);
      if (projected.z > 1) continue;   // behind the camera
      var x = (projected.x * 0.5 + 0.5) * w;
      var y = (-projected.y * 0.5 + 0.5) * h;
      if (x < -60 || x > w + 60 || y < -20 || y > h + 20) continue;
      var dx = positions[i * 3] - camera.position.x;
      var dy = positions[i * 3 + 1] - camera.position.y;
      var dz = positions[i * 3 + 2] - camera.position.z;
      var rank = 2;
      if (i === selectedIndex) rank = 0;
      else if (selectedNeighbours[i]) rank = 1;
      // The dot's on-screen diameter, straight from the shader, clamps and all.
      var depth = Math.max(-projectedDepth(i), 0.001);
      var dot = Math.min(
        Math.max((nodeSizes[i] * points.material.uniforms.uScale.value) / depth,
                 DOT_MIN_PX),
        DOT_MAX_PX
      ) / renderer.getPixelRatio();
      var size = LABEL_SIZE * (dot / LABEL_REFERENCE_DOT);
      if (size < LABEL_MIN) continue;
      labelQueue.push({
        i: i, x: x, y: y, rank: rank, dot: dot,
        size: Math.min(size, LABEL_MAX),
        d: dx * dx + dy * dy + dz * dz
      });
    }
    labelQueue.sort(function (a, b) { return a.rank - b.rank || a.d - b.d; });

    labelCtx.textBaseline = 'middle';
    var occupied = {};
    var drawn = 0;
    for (var k = 0; k < labelQueue.length && drawn < MAX_LABELS; k++) {
      var item = labelQueue[k];
      var col = Math.floor(item.x / (item.size * 6));
      var row = Math.floor(item.y / (item.size + 3));
      var key = col + ':' + row;
      var keyNext = (col + 1) + ':' + row;
      if (occupied[key] || occupied[keyNext]) continue;
      occupied[key] = true;
      occupied[keyNext] = true;
      labelCtx.font = item.size.toFixed(1) + 'px ' + LABEL_FAMILY;
      lastLabelSizes[ids[item.i]] = { text: item.size, dot: item.dot };
      labelCtx.fillStyle = item.i === selectedIndex ? LABEL_SELECTED_COLOR : LABEL_COLOR;
      labelCtx.fillText(titles[item.i], item.x + item.dot * 0.5 + item.size * 0.35,
                        item.y + 0.5);
      drawn++;
    }
  }

  var depthVector = new THREE.Vector3();

  function projectedDepth(index) {
    depthVector.set(
      positions[index * 3], positions[index * 3 + 1], positions[index * 3 + 2]
    );
    return depthVector.applyMatrix4(camera.matrixWorldInverse).z;
  }

  function frame() {
    requestAnimationFrame(frame);
    if (alpha > 0) {
      tick();
      syncGeometry();
      if (initialLayout && !userMovedCamera && ticksSinceGraph % 20 === 0) {
        fitCamera();
      }
      if (alpha === 0) initialLayout = false;
      needsRender = true;
    }
    if (!dragging && ids.length > 0) {
      spherical.theta += AUTO_ROTATE;
      needsRender = true;
    }
    if (needsRender) {
      needsRender = false;
      updateCamera();
      renderer.render(scene, camera);
      drawLabels();
    }
  }

  // ----------------------------------------------------------- interaction
  var dragging = 0;         // 0 none, 1 rotate, 2 pan
  var lastX = 0, lastY = 0, downX = 0, downY = 0, downButton = -1;
  var right = new THREE.Vector3();
  var up = new THREE.Vector3();

  canvas.addEventListener('contextmenu', function (e) { e.preventDefault(); });

  canvas.addEventListener('pointerdown', function (e) {
    canvas.setPointerCapture(e.pointerId);
    downX = e.clientX; downY = e.clientY;
    lastX = e.clientX; lastY = e.clientY;
    downButton = e.button;
    dragging = e.button === 0 ? 1 : 2;
    canvas.classList.add('grabbing');
  });

  canvas.addEventListener('pointermove', function (e) {
    if (!dragging) {
      canvas.classList.toggle('pointing', pick(e.clientX, e.clientY) >= 0);
      return;
    }
    var dx = e.clientX - lastX;
    var dy = e.clientY - lastY;
    lastX = e.clientX; lastY = e.clientY;
    if (dx === 0 && dy === 0) return;

    if (dragging === 1) {
      spherical.theta -= dx * 0.0055;
      spherical.phi -= dy * 0.0055;
      var eps = 0.02;
      spherical.phi = Math.max(eps, Math.min(Math.PI - eps, spherical.phi));
    } else {
      camera.updateMatrixWorld();
      right.setFromMatrixColumn(camera.matrixWorld, 0);
      up.setFromMatrixColumn(camera.matrixWorld, 1);
      var k = spherical.radius * 0.0016;
      target.addScaledVector(right, -dx * k);
      target.addScaledVector(up, dy * k);
    }
    userMovedCamera = true;
    needsRender = true;
  });

  canvas.addEventListener('pointerup', function (e) {
    if (canvas.hasPointerCapture(e.pointerId)) canvas.releasePointerCapture(e.pointerId);
    var moved = Math.abs(e.clientX - downX) + Math.abs(e.clientY - downY);
    dragging = 0;
    canvas.classList.remove('grabbing');
    if (downButton === 0 && moved < 5) {
      var hit = pick(e.clientX, e.clientY);
      if (hit >= 0) openNode(hit);
    }
    downButton = -1;
  });

  canvas.addEventListener('pointercancel', function () {
    dragging = 0;
    canvas.classList.remove('grabbing');
  });

  canvas.addEventListener('wheel', function (e) {
    e.preventDefault();
    var factor = Math.exp(Math.sign(e.deltaY) * 0.16);
    spherical.radius = Math.max(4, Math.min(20000, spherical.radius * factor));
    userMovedCamera = true;
    needsRender = true;
  }, { passive: false });

  function pick(clientX, clientY) {
    if (ids.length === 0) return -1;
    var rect = canvas.getBoundingClientRect();
    var pointer = new THREE.Vector2(
      ((clientX - rect.left) / rect.width) * 2 - 1,
      -((clientY - rect.top) / rect.height) * 2 + 1
    );
    updateCamera();
    // positions change every tick, so the cached bounding sphere is stale
    points.geometry.computeBoundingSphere();
    raycaster.setFromCamera(pointer, camera);
    var hits = raycaster.intersectObject(points, false);
    if (!hits.length) return -1;
    var best = hits[0];
    for (var i = 1; i < hits.length; i++) {
      if (hits[i].distanceToRay !== undefined && best.distanceToRay !== undefined) {
        if (hits[i].distanceToRay < best.distanceToRay * 0.7) best = hits[i];
      }
    }
    return best.index !== undefined ? best.index : -1;
  }

  function openNode(index) {
    if (index < 0 || index >= ids.length) return;
    if (index === selectedIndex) {
      // Clicking the selected node again just drops the selection.
      setSelection('');
      if (bridge) bridge.clearSelection();
      return;
    }
    setSelection(ids[index]);
    if (bridge) bridge.openNote(ids[index]);
  }

  // --------------------------------------------------------------- bridge
  var currentSelection = '';

  function setSelection(id) {
    currentSelection = id || '';
    var next = (currentSelection && indexOf[currentSelection] !== undefined)
      ? indexOf[currentSelection]
      : -1;
    if (next === selectedIndex) return;
    selectedIndex = next;
    applyColors();
  }

  function onGraphJson(json) {
    var data;
    try {
      data = JSON.parse(json);
    } catch (err) {
      return;
    }
    setGraph(data);
  }

  function connect() {
    if (typeof qt === 'undefined' || !qt.webChannelTransport) return;
    new QWebChannel(qt.webChannelTransport, function (channel) {
      bridge = channel.objects.bridge;
      bridge.graphChanged.connect(onGraphJson);
      bridge.nodeSelected.connect(setSelection);
      bridge.requestGraph(function (json) {
        onGraphJson(json);
        bridge.frontendReady();
      });
    });
  }

  // Small read-only hook, handy for debugging and smoke tests from Python.
  window.__graphDebug = {
    state: function () {
      return {
        nodes: ids.length,
        edges: edges.length / 2,
        alpha: alpha,
        radius: spherical.radius,
        theta: spherical.theta,
        selected: selectedIndex >= 0 ? ids[selectedIndex] : '',
        spread: (function () {
          var xs = 0, ys = 0, zs = 0;
          for (var i = 0; i < ids.length; i++) {
            xs += Math.abs(positions[i * 3]);
            ys += Math.abs(positions[i * 3 + 1]);
            zs += Math.abs(positions[i * 3 + 2]);
          }
          var n = Math.max(ids.length, 1);
          return [xs / n, ys / n, zs / n];
        })()
      };
    },
    labels: function () { return lastLabelSizes; },
    zoom: function (steps) {
      for (var i = 0; i < Math.abs(steps); i++) {
        spherical.radius = Math.max(4, Math.min(20000,
          spherical.radius * Math.exp(Math.sign(steps) * 0.16)));
      }
      userMovedCamera = true;
      needsRender = true;
      return spherical.radius;
    },
    position: function (id) {
      var i = indexOf[id];
      if (i === undefined) return null;
      return [positions[i * 3], positions[i * 3 + 1], positions[i * 3 + 2]];
    },
    screen: function (id) {
      var i = indexOf[id];
      if (i === undefined) return null;
      updateCamera();
      camera.updateMatrixWorld();
      var v = new THREE.Vector3(
        positions[i * 3], positions[i * 3 + 1], positions[i * 3 + 2]
      ).project(camera);
      var rect = canvas.getBoundingClientRect();
      return [
        Math.round(rect.left + ((v.x + 1) / 2) * rect.width),
        Math.round(rect.top + ((1 - v.y) / 2) * rect.height)
      ];
    }
  };

  initThree();
  setGraph({ nodes: [], edges: [] });
  frame();
  connect();
})();
