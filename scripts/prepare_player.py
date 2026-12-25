# V2.3 Stereo Fidelity

audio = root/'assets/web/js/chunkedAudioEngine.js'

patch(audio,
    '  const master = ctx.createGain();',
    '''  function stereoNode(node) {
    node.channelCount = 2;
    node.channelCountMode = "explicit";
    node.channelInterpretation = "speakers";
    return node;
  }

  const master = stereoNode(ctx.createGain());
  const headroom = Math.pow(10, -3 / 20);
  master.gain.value = headroom;''')

patch(audio,
    '  const buses = Array.from({ length: INPUT_COUNT }, () => ctx.createGain());',
    '  const buses = Array.from({ length: INPUT_COUNT }, () => stereoNode(ctx.createGain()));')

patch(audio,
    '''          numberOfOutputs: 1,
          outputChannelCount: [2],''',
    '''          numberOfOutputs: 1,
          channelCount: 2,
          channelCountMode: "explicit",
          channelInterpretation: "speakers",
          outputChannelCount: [2],''')

patch(audio,
    '''    const gain = ctx.createGain();
    const analyser = ctx.createAnalyser();''',
    '''    const gain = stereoNode(ctx.createGain());
    const analyser = stereoNode(ctx.createAnalyser());''')

patch(audio,
    'master.gain.setTargetAtTime(Math.max(0, v), ctx.currentTime, 0.01);',
    'master.gain.setTargetAtTime(Math.max(0, v) * headroom, ctx.currentTime, 0.01);')

print("PASS: Stereo fidelity patches applied")
