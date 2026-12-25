"""Tests for `Library.ML`, with its kernels for a GPU."""

import unittest

from test_stdlib_media_ml import ROOT, _SharedStoreTestCase


class TestStdlibML(_SharedStoreTestCase):
    def test_tensor_ops_norms_rope_and_quantization(self):
        lines = self._run(["Library.Core", "Library.ML"], """
import Library.ML.{Autograd, DType, GGUF, OpTables, Quantization, Tensor};

bool near(f64 a, f64 b, f64 tol) {
	return Math.absFloat(a - b) < tol;
}

void main() {
	// DTypeTables, OpTables, operators, encapsulation, at2D IndexError on OOB
	Tensor x1 = Tensor.full([2], 3.0);
	Tensor x2 = Tensor.full([2], 1.5);
	Tensor xSum = x1 + x2;
	Tensor xDiff = x1 - x2;
	Tensor xProd = x1 * x2;
	Vector<i64> shCopy = x1.shape;
	shCopy[0] = 999;
	bool shapeEncapOk = x1.dim(0) == 2 && x1.elementCount == 2;
	bool badTCtor1 = false;
	try { Tensor([2, 3], [3, 1], MemoryRange.allocate<f32>(2), 6); } catch (InvalidArgumentError e) { badTCtor1 = true; }
	bool badTCtor2 = false;
	try { Tensor([2, 3], [1, 1], MemoryRange.allocate<f32>(6), 6); } catch (InvalidArgumentError e) { badTCtor2 = true; }
	Tensor m2 = Tensor.zeros([2, 3]);
	bool oobAt2D = false;
	try { m2.at2D(2, 0); } catch (IndexError e) { oobAt2D = true; }
	bool oobSet2D = false;
	try { m2.setAt2D(0, 3, 1.0); } catch (IndexError e) { oobSet2D = true; }
	bool badRank2D = false;
	try { x1.at2D(0, 0); } catch (InvalidArgumentError e) { badRank2D = true; }
	Console.print(shapeEncapOk && badTCtor1 && badTCtor2 && oobAt2D && oobSet2D && badRank2D && xSum[0] == 4.5 && xDiff[0] == 1.5 && xProd[0] == 4.5 && (xSum == Tensor.full([2], 4.5)) && x1.toString() == "Tensor(shape=[2], elementCount=2)" && dtypeBlockBytes(DType.Q8_0) == 34 && dtypeBlockElements(DType.Q4_0) == 32 && dtypeStorageBytes(DType.Q8_0, 64) == 68 && dtypeFromGGUFType(8) == DType.Q8_0 && dtypeFromSafetensorsName("F32") == DType.F32 && tapeOpArity(TapeOp.MatMul) == 2 && tapeOpIsDifferentiable(TapeOp.SiLU));

	// Multi-tile matMul (35x34 @ 34x33) & transpose verified against reference dot product
	Tensor a = Tensor.randn([35, 34], 101, 0.5);
	Tensor b = Tensor.randn([34, 33], 202, 0.5);
	Tensor c = a.matMul(b);
	Tensor aT = a.transpose();
	f64 ref = 0.0;
	for (i64 k = 0; k < 34; k += 1) {
		ref += f64(a.at2D(33, k)) * f64(b.at2D(k, 32));
	}
	Console.print(c.dim(0) == 35 && c.dim(1) == 33 && aT.dim(0) == 34 && aT.at2D(5, 3) == a.at2D(3, 5) && near(f64(c.at2D(33, 32)), ref, 1e-4));

	// Softmax (shift-invariant, 1e30, -Inf, +Inf) and SiLU saturation
	Tensor logits = Tensor.zeros([1, 4]);
	logits.setAt2D(0, 0, 1.0); logits.setAt2D(0, 1, 2.0); logits.setAt2D(0, 2, 3.0); logits.setAt2D(0, 3, 4.0);
	Tensor p1 = logits.softmax();
	Tensor p2 = (logits + Tensor.full([1, 4], 1000.0)).softmax();
	Tensor bigRow = Tensor.full([1, 2], 1e30).softmax();
	Tensor negInf = Tensor.full([1, 2], Math.f32FromBits(0xFF800000)).softmax();
	Tensor posInf = Tensor.zeros([1, 2]); posInf[0] = Math.f32FromBits(0x7F800000); posInf[1] = 1.0;
	Tensor posInfOut = posInf.softmax();
	Tensor siluExt = Tensor.zeros([2]); siluExt[0] = -100.0; siluExt[1] = 100.0;
	Tensor siluOut = siluExt.silu();
	Console.print(near(f64(p1.sum()), 1.0, 1e-5) && near(f64(p1[3]), f64(p2[3]), 1e-5) && p1.argmax() == 3 && near(f64(bigRow[0]), 0.5, 1e-5) && near(f64(negInf[0]), 0.5, 1e-5) && posInfOut[0] == 1.0 && posInfOut[1] == 0.0 && siluOut[0] == 0.0 && siluOut[1] == 100.0);

	// LayerNorm, RMSNorm, RoPE + invalid eps/theta rejection
	Tensor v = Tensor.zeros([1, 4]);
	v.setAt2D(0, 0, 1.0); v.setAt2D(0, 1, 2.0); v.setAt2D(0, 2, 3.0); v.setAt2D(0, 3, 4.0);
	Tensor ln = v.layerNorm();
	Tensor rn = v.rmsNorm();
	f64 rnSq = 0.0;
	for (i64 i = 0; i < 4; i += 1) { rnSq += f64(rn[i]) * f64(rn[i]); }
	bool badLnEps = false; try { v.layerNorm(null, null, 0.0); } catch (InvalidArgumentError e) { badLnEps = true; }
	bool badRnEps = false; try { v.rmsNorm(null, f32(Math.nan())); } catch (InvalidArgumentError e) { badRnEps = true; }
	bool badRopeTh = false; try { v.rope(0, 0.0); } catch (InvalidArgumentError e) { badRopeTh = true; }
	Console.print(badLnEps && badRnEps && badRopeTh && near(f64(ln.mean()), 0.0, 1e-5) && near(rnSq / 4.0, 1.0, 1e-4));

	// RoPE: position 0 identity + position 5 preserves L2 norm
	Tensor rIn = Tensor.randn([6, 8], 77, 1.0);
	Tensor rOut = rIn.rope(0, 10000.0);
	bool pos0Same = true;
	f64 normIn = 0.0;
	f64 normOut = 0.0;
	for (i64 d = 0; d < 8; d += 1) {
		if (!near(f64(rIn.at2D(0, d)), f64(rOut.at2D(0, d)), 1e-6)) { pos0Same = false; }
		normIn += f64(rIn.at2D(5, d)) * f64(rIn.at2D(5, d));
		normOut += f64(rOut.at2D(5, d)) * f64(rOut.at2D(5, d));
	}
	Console.print(pos0Same && near(normIn, normOut, 1e-4));

	// Extracted Quantization module: Q8_0 / Q4_0 round-trip + NaN/overflow scale rejection
	Tensor qSrc = Tensor.randn([64], 303, 1.0);
	MemoryRange<u8> q8Bytes = Quantization.quantizeQ8_0(qSrc);
	Tensor q8Dec = Quantization.dequantizeQ8_0(q8Bytes, qSrc.shape);
	MemoryRange<u8> q4Bytes = Quantization.quantizeQ4_0(qSrc);
	Tensor q4Dec = Quantization.dequantizeQ4_0(q4Bytes, qSrc.shape);
	f64 maxE8 = 0.0;
	f64 maxE4 = 0.0;
	for (i64 i = 0; i < 64; i += 1) {
		f64 e8 = Math.absFloat(f64(qSrc[i] - q8Dec[i]));
		f64 e4 = Math.absFloat(f64(qSrc[i] - q4Dec[i]));
		if (e8 > maxE8) { maxE8 = e8; }
		if (e4 > maxE4) { maxE4 = e4; }
	}
	Tensor qNan = Tensor.zeros([32]); qNan[0] = f32(Math.nan());
	Tensor qHuge = Tensor.zeros([32]); qHuge[0] = 1e9;
	bool cQ8Nan = false; try { Quantization.quantizeQ8_0(qNan); } catch (InvalidArgumentError e) { cQ8Nan = true; }
	bool cQ8Huge = false; try { Quantization.quantizeQ8_0(qHuge); } catch (InvalidArgumentError e) { cQ8Huge = true; }
	bool cQ4Huge = false; try { Quantization.quantizeQ4_0(qHuge); } catch (InvalidArgumentError e) { cQ4Huge = true; }
	Console.print(cQ8Nan && cQ8Huge && cQ4Huge && q8Bytes.length == 68 && q4Bytes.length == 36 && maxE8 < 0.03 && maxE4 < 0.4);
}
""")
        self.assertEqual(lines, ["true"] * 6)

    def test_autograd_tied_weights_ilayer_mha_and_identity_optimizers(self):
        lines = self._run(["Library.Core", "Library.ML"], """
import Library.ML.{Autograd, Layers, Optimizers, Tensor};

f64 evalFullGraph(Tensor x, Tensor w, Tensor b, Tensor target) {
	AutogradTape t = AutogradTape();
	VarNode h = t.silu(t.add(t.matMul(t.constant(x), t.param(w)), t.param(b)));
	return f64(t.mseLoss(h, t.constant(target)).value[0]);
}

f64 evalNewOps(Tensor x, Tensor target) {
	AutogradTape t = AutogradTape();
	VarNode h2 = t.rmsNorm(t.reshape(t.transpose(t.gelu(t.layerNorm(t.param(x)))), [2, 3]));
	return f64(t.crossEntropy(h2, t.add(t.param(target), t.softmax(h2))).value[0]);
}

f64 evalTied(Tensor x, Linear l1, Linear l2) {
	AutogradTape t = AutogradTape();
	return f64(t.sum(l2.forwardTape(t, l1.forwardTape(t, t.constant(x)))).value[0]);
}

f64 evalLayerLoss(ILayer layer, Tensor x, Tensor target) {
	AutogradTape t = AutogradTape();
	return f64(t.mseLoss(layer.forwardTape(t, t.constant(x)), t.constant(target)).value[0]);
}

void main() {
	// 1. Cross-tape VarNode identity check (===) + SiLU saturation backward
	AutogradTape t1 = AutogradTape(); AutogradTape t2 = AutogradTape();
	VarNode a1 = t1.param(Tensor.ones([2])); VarNode a2 = t2.param(Tensor.ones([2]));
	bool cCrossOp = false; try { t2.add(a1, a2); } catch (InvalidArgumentError e) { cCrossOp = true; }
	VarNode loss1 = t1.sum(a1);
	bool cCrossBwd = false; try { t2.backward(loss1); } catch (InvalidArgumentError e) { cCrossBwd = true; }
	AutogradTape satTape = AutogradTape(); Tensor satX = Tensor.zeros([2]); satX[0] = -100.0; satX[1] = 100.0;
	VarNode satN = satTape.param(satX); satTape.backward(satTape.sum(satTape.silu(satN)));
	Console.print(cCrossOp && cCrossBwd && satN.grad[0] == 0.0 && satN.grad[1] == 1.0);

	// 2. Finite-difference gradient check across all 15 TapeOp variants + tied-weight reuse
	Tensor x = Tensor.randn([3, 2], 11, 0.8); Tensor w = Tensor.randn([2, 2], 22, 0.6);
	Tensor b = Tensor.randn([2], 33, 0.3); Tensor target = Tensor.randn([3, 2], 44, 0.5);
	AutogradTape tape = AutogradTape(); VarNode wn = tape.param(w); VarNode bn = tape.param(b);
	tape.backward(tape.mseLoss(tape.silu(tape.add(tape.matMul(tape.constant(x), wn), bn)), tape.constant(target)));
	f32 eps = 1e-3; f64 maxErr = 0.0;
	for (i64 i = 0; i < w.elementCount; i += 1) {
		f32 o = w[i]; w[i] = o + eps; f64 lp = evalFullGraph(x, w, b, target);
		w[i] = o - eps; f64 lm = evalFullGraph(x, w, b, target); w[i] = o;
		f64 err = Math.absFloat(f64(wn.grad[i]) - (lp - lm) / (2.0 * f64(eps)));
		if (err > maxErr) { maxErr = err; }
	}
	for (i64 i = 0; i < b.elementCount; i += 1) {
		f32 o = b[i]; b[i] = o + eps; f64 lp = evalFullGraph(x, w, b, target);
		b[i] = o - eps; f64 lm = evalFullGraph(x, w, b, target); b[i] = o;
		f64 err = Math.absFloat(f64(bn.grad[i]) - (lp - lm) / (2.0 * f64(eps)));
		if (err > maxErr) { maxErr = err; }
	}
	Tensor nx = Tensor.randn([3, 2], 88, 0.7); Tensor nt = Tensor.full([2, 3], 0.2);
	AutogradTape ntape = AutogradTape(); VarNode nxn = ntape.param(nx); VarNode ntn = ntape.param(nt);
	VarNode nh2 = ntape.rmsNorm(ntape.reshape(ntape.transpose(ntape.gelu(ntape.layerNorm(nxn))), [2, 3]));
	ntape.backward(ntape.crossEntropy(nh2, ntape.add(ntn, ntape.softmax(nh2))));
	for (i64 i = 0; i < nx.elementCount; i += 1) {
		f32 o = nx[i]; nx[i] = o + eps; f64 lp = evalNewOps(nx, nt);
		nx[i] = o - eps; f64 lm = evalNewOps(nx, nt); nx[i] = o;
		f64 err = Math.absFloat(f64(nxn.grad[i]) - (lp - lm) / (2.0 * f64(eps)));
		if (err > maxErr) { maxErr = err; }
	}
	// Tied weights: two Linear layers sharing the exact same Tensor weight accumulate BOTH gradients on one VarNode.
	Tensor sharedW = Tensor.randn([2, 2], 707, 0.5);
	Linear tl1 = Linear(2, 2, sharedW, Tensor.zeros([2])); Linear tl2 = Linear(2, 2, sharedW, Tensor.zeros([2]));
	AutogradTape tiedTape = AutogradTape();
	tiedTape.backward(tiedTape.sum(tl2.forwardTape(tiedTape, tl1.forwardTape(tiedTape, tiedTape.constant(x)))));
	VarNode? swNode = tiedTape.paramNode(sharedW);
	Vector<VarNode> dedupNodes = tiedTape.paramNodesFor([sharedW, tl1.bias, sharedW, tl2.bias]);
	bool tiedOk = swNode != null && dedupNodes.length == 3;
	if (swNode != null) {
		for (i64 i = 0; i < sharedW.elementCount; i += 1) {
			f32 o = sharedW[i]; sharedW[i] = o + eps; f64 lp = evalTied(x, tl1, tl2);
			sharedW[i] = o - eps; f64 lm = evalTied(x, tl1, tl2); sharedW[i] = o;
			if (Math.absFloat(f64(swNode.grad[i]) - (lp - lm) / (2.0 * f64(eps))) > 1e-3) { tiedOk = false; }
		}
	}
	Console.print(maxErr < 5e-4 && tiedOk);

	// 3. ILayer & IOptimizer polymorphism: XOR training with AdamW + reordered-param identity check
	Tensor xorX = Tensor.zeros([4, 2]);
	xorX.setAt2D(1, 1, 1.0); xorX.setAt2D(2, 0, 1.0); xorX.setAt2D(3, 0, 1.0); xorX.setAt2D(3, 1, 1.0);
	Tensor xorY = Tensor.zeros([4, 1]); xorY.setAt2D(1, 0, 1.0); xorY.setAt2D(2, 0, 1.0);
	ILayer mlpLayer = MLPBlock(2, 8, 1, 1337); IOptimizer opt = AdamW(0.05, 0.9, 0.999, 1e-8, 0.0);
	f32 firstLoss = 0.0; f32 lastLoss = 0.0;
	for (i64 step = 0; step < 200; step += 1) {
		AutogradTape tr = AutogradTape();
		VarNode l = tr.mseLoss(mlpLayer.forwardTape(tr, tr.constant(xorX)), tr.constant(xorY));
		if (step == 0) { firstLoss = l.value[0]; }
		lastLoss = l.value[0]; tr.backward(l);
		Vector<VarNode> ps = tr.paramNodesFor(mlpLayer.parameters());
		opt.step(ps); opt.zeroGrad(ps);
	}
	Tensor fp = mlpLayer.forward(xorX);
	Console.print(lastLoss < firstLoss * 0.05 && lastLoss < 0.01 && fp.at2D(0, 0) < 0.2 && fp.at2D(1, 0) > 0.8 && fp.at2D(2, 0) > 0.8 && fp.at2D(3, 0) < 0.2);

	// Reordered parameter vectors produce identical AdamW and SGD updates because state is keyed by Tensor identity (===).
	Tensor pa1 = Tensor.full([2], 1.0); Tensor pb1 = Tensor.full([2], -2.0); Tensor pa2 = pa1.clone(); Tensor pb2 = pb1.clone();
	AdamW oa1 = AdamW(0.1, 0.9, 0.999, 1e-8, 0.01); AdamW oa2 = AdamW(0.1, 0.9, 0.999, 1e-8, 0.01);
	SGD os1 = SGD(0.1, 0.8, 0.01); SGD os2 = SGD(0.1, 0.8, 0.01);
	Tensor sa1 = Tensor.full([2], 1.0); Tensor sb1 = Tensor.full([2], -2.0); Tensor sa2 = sa1.clone(); Tensor sb2 = sb1.clone();
	for (i64 step = 0; step < 3; step += 1) {
		AutogradTape ta1 = AutogradTape(); VarNode va1 = ta1.param(pa1); VarNode vb1 = ta1.param(pb1);
		va1.grad[0] = 0.5; va1.grad[1] = -0.3; vb1.grad[0] = -1.2; vb1.grad[1] = 0.7; oa1.step([va1, vb1]);
		AutogradTape ta2 = AutogradTape(); VarNode va2 = ta2.param(pa2); VarNode vb2 = ta2.param(pb2);
		va2.grad[0] = 0.5; va2.grad[1] = -0.3; vb2.grad[0] = -1.2; vb2.grad[1] = 0.7; oa2.step(step == 1 ? [vb2, va2] : [va2, vb2]);
		AutogradTape ts1 = AutogradTape(); VarNode vsa1 = ts1.param(sa1); VarNode vsb1 = ts1.param(sb1);
		vsa1.grad[0] = 0.5; vsa1.grad[1] = -0.3; vsb1.grad[0] = -1.2; vsb1.grad[1] = 0.7; os1.step([vsa1, vsb1]);
		AutogradTape ts2 = AutogradTape(); VarNode vsa2 = ts2.param(sa2); VarNode vsb2 = ts2.param(sb2);
		vsa2.grad[0] = 0.5; vsa2.grad[1] = -0.3; vsb2.grad[0] = -1.2; vsb2.grad[1] = 0.7; os2.step(step == 1 ? [vsb2, vsa2] : [vsa2, vsb2]);
	}
	Console.print(pa1 == pa2 && pb1 == pb2 && sa1 == sa2 && sb1 == sb2);

	// 4. RMSNormLayer & MultiHeadAttention implement ILayer with exact forwardTape gradients & causal zero-leakage
	bool cAdamB1 = false; try { AdamW(0.01, 1.0, 0.999, 1e-8, 0.0); } catch (InvalidArgumentError e) { cAdamB1 = true; }
	bool cAdamEps = false; try { AdamW(0.01, 0.9, 0.999, 0.0, 0.0); } catch (InvalidArgumentError e) { cAdamEps = true; }
	bool cLinShape = false; try { Linear(2, 3, Tensor.zeros([3, 2]), Tensor.zeros([3])); } catch (InvalidArgumentError e) { cLinShape = true; }
	bool cRMSEps = false; try { RMSNormLayer(4, 0.0); } catch (InvalidArgumentError e) { cRMSEps = true; }
	RMSNormLayer norm = RMSNormLayer(4); MultiHeadAttention mha = MultiHeadAttention(4, 2, 99, true);
	Tensor seq1 = Tensor.randn([3, 4], 501, 0.5); Tensor seq2 = seq1.clone();
	for (i64 d = 0; d < 4; d += 1) { seq2.setAt2D(2, d, 1e12); }
	Tensor out1 = mha.forward(norm.forward(seq1)); Tensor out2 = mha.forward(norm.forward(seq2));
	AutogradTape tCausal1 = AutogradTape(); Tensor tapeOut1 = mha.forwardTape(tCausal1, norm.forwardTape(tCausal1, tCausal1.constant(seq1))).value;
	AutogradTape tCausal2 = AutogradTape(); Tensor tapeOut2 = mha.forwardTape(tCausal2, norm.forwardTape(tCausal2, tCausal2.constant(seq2))).value;
	bool causalAndParityOk = true;
	for (i64 t = 0; t < 3; t += 1) {
		for (i64 d = 0; d < 4; d += 1) {
			if (Math.absFloat(f64(out1.at2D(t, d) - tapeOut1.at2D(t, d))) > 1e-5) { causalAndParityOk = false; }
			if (t < 2 && (Math.absFloat(f64(out1.at2D(t, d) - out2.at2D(t, d))) > 1e-6 || Math.absFloat(f64(tapeOut1.at2D(t, d) - tapeOut2.at2D(t, d))) > 1e-6)) { causalAndParityOk = false; }
		}
	}
	Tensor mhaTgt = Tensor.randn([3, 4], 601, 0.4);
	AutogradTape rmsT = AutogradTape(); rmsT.backward(rmsT.mseLoss(norm.forwardTape(rmsT, rmsT.constant(seq1)), rmsT.constant(mhaTgt)));
	VarNode? rmsWn = rmsT.paramNode(norm.weight);
	bool layerGradOk = rmsWn != null && norm.parameters().length == 1 && mha.parameters().length == 8;
	if (rmsWn != null) {
		for (i64 i = 0; i < norm.weight.elementCount; i += 1) {
			f32 o = norm.weight[i]; norm.weight[i] = o + eps; f64 lp = evalLayerLoss(norm, seq1, mhaTgt);
			norm.weight[i] = o - eps; f64 lm = evalLayerLoss(norm, seq1, mhaTgt); norm.weight[i] = o;
			if (Math.absFloat(f64(rmsWn.grad[i]) - (lp - lm) / (2.0 * f64(eps))) > 1e-3) { layerGradOk = false; }
		}
	}
	AutogradTape mhaT = AutogradTape(); mhaT.backward(mhaT.mseLoss(mha.forwardTape(mhaT, mhaT.constant(seq1)), mhaT.constant(mhaTgt)));
	VarNode? qWn = mhaT.paramNode(mha.qProj.weight);
	if (qWn == null) { layerGradOk = false; } else {
		for (i64 i = 0; i < 4; i += 1) {
			f32 o = mha.qProj.weight[i]; mha.qProj.weight[i] = o + eps; f64 lp = evalLayerLoss(mha, seq1, mhaTgt);
			mha.qProj.weight[i] = o - eps; f64 lm = evalLayerLoss(mha, seq1, mhaTgt); mha.qProj.weight[i] = o;
			if (Math.absFloat(f64(qWn.grad[i]) - (lp - lm) / (2.0 * f64(eps))) > 1e-3) { layerGradOk = false; }
		}
	}
	Tensor seq3 = Tensor.randn([2, 3, 4], 709, 0.6); Tensor tgt3 = Tensor.randn([2, 3, 4], 710, 0.4);
	Tensor fwd3 = norm.forward(seq3);
	AutogradTape rms3T = AutogradTape(); VarNode seq3N = rms3T.param(seq3);
	VarNode rms3Out = norm.forwardTape(rms3T, seq3N);
	bool rank3Ok = rms3Out.value.rank == 3 && rms3Out.value == fwd3;
	rms3T.backward(rms3T.mseLoss(rms3Out, rms3T.constant(tgt3)));
	VarNode? rms3Wn = rms3T.paramNode(norm.weight);
	if (rms3Wn == null) { rank3Ok = false; } else {
		for (i64 i = 0; i < norm.weight.elementCount; i += 1) {
			f32 o = norm.weight[i]; norm.weight[i] = o + eps; f64 lp = evalLayerLoss(norm, seq3, tgt3);
			norm.weight[i] = o - eps; f64 lm = evalLayerLoss(norm, seq3, tgt3); norm.weight[i] = o;
			if (Math.absFloat(f64(rms3Wn.grad[i]) - (lp - lm) / (2.0 * f64(eps))) > 1e-3) { rank3Ok = false; }
		}
		for (i64 i = 0; i < 4; i += 1) {
			f32 o = seq3[i]; seq3[i] = o + eps; f64 lp = evalLayerLoss(norm, seq3, tgt3);
			seq3[i] = o - eps; f64 lm = evalLayerLoss(norm, seq3, tgt3); seq3[i] = o;
			if (Math.absFloat(f64(seq3N.grad[i]) - (lp - lm) / (2.0 * f64(eps))) > 1e-3) { rank3Ok = false; }
		}
	}
	Console.print(cAdamB1 && cAdamEps && cLinShape && cRMSEps && causalAndParityOk && layerGradOk && rank3Ok);
}
""")
        self.assertEqual(lines, ["true"] * 5)

    def test_safetensors_and_gguf_codecs_and_malformed_rejections(self):
        lines = self._run(["Library.Core", "Library.ML"], """
import Library.Core.Bytes.Bits;
import Library.Core.Bytes.Bytes;
import Library.Core.Bytes.ByteWriter;
import Library.Core.Bytes.Hex;
import Library.ML.{DType, GGUF, ModelHeaders, Safetensors, Tensor};

const u32 TEST_GGUF_MAGIC = 0x46554747;

void main() {
	// 1. SafetensorsCodec encode/decode + consistent inspection API (tensors, findTensor, tensorBytes, tensorF32)
	Map<string, Tensor> tensors = Map<string, Tensor>();
	Tensor w = Tensor.randn([2, 3], 7, 1.0);
	Tensor b = Tensor.full([3], 0.25);
	tensors["bias"] = b;
	tensors["weight"] = w;
	Map<string, string> meta = Map<string, string>();
	meta["format"] = "pt";
	SafetensorsFile st = SafetensorsCodec.decode(SafetensorsCodec.encode(tensors, meta));
	Tensor wRead = st.tensorF32("weight");
	Tensor bRead = st.tensorF32("bias");
	SafetensorsEntry? stW = st.findTensor("weight");
	Console.print(st.length == 2 && st.tensors.length == 2 && stW != null && stW.shape.length == 2 && stW.byteSize == 24 && st.tensorBytes("weight").length == 24 && st.metadataValue("format") == "pt" && st.metadata["format"] == "pt" && wRead == w && bRead == b);

	// Malformed Safetensors: overlapping, OOB, duplicate tensor name, shape overflow -> FormatError
	string overlapJSON = "{\\"a\\":{\\"dtype\\":\\"F32\\",\\"shape\\":[2],\\"data_offsets\\":[0,8]},\\"b\\":{\\"dtype\\":\\"F32\\",\\"shape\\":[2],\\"data_offsets\\":[4,12]}}";
	ByteWriter badOv = ByteWriter();
	badOv.writeBytes(SafetensorsHeaderLen(u64(overlapJSON.length)).encode()); badOv.writeString(overlapJSON);
	for (i64 k = 0; k < 12; k += 1) { badOv.writeU8(0); }
	bool cOv = false; try { SafetensorsCodec.decode(badOv.toMemoryRange()); } catch (FormatError e) { cOv = true; }

	string oobJSON = "{\\"a\\":{\\"dtype\\":\\"F32\\",\\"shape\\":[2],\\"data_offsets\\":[0,8]}}";
	ByteWriter badOob = ByteWriter();
	badOob.writeBytes(SafetensorsHeaderLen(u64(oobJSON.length)).encode()); badOob.writeString(oobJSON); badOob.writeU32LE(0);
	bool cOob = false; try { SafetensorsCodec.decode(badOob.toMemoryRange()); } catch (FormatError e) { cOob = true; }

	string dupJSON = "{\\"a\\":{\\"dtype\\":\\"F32\\",\\"shape\\":[1],\\"data_offsets\\":[0,4]},\\"a\\":{\\"dtype\\":\\"F32\\",\\"shape\\":[1],\\"data_offsets\\":[4,8]}}";
	ByteWriter badDup = ByteWriter();
	badDup.writeBytes(SafetensorsHeaderLen(u64(dupJSON.length)).encode()); badDup.writeString(dupJSON); badDup.writeU64LE(0);
	bool cStDup = false; try { SafetensorsCodec.decode(badDup.toMemoryRange()); } catch (FormatError e) { cStDup = true; }

	string bigShapeJSON = "{\\"a\\":{\\"dtype\\":\\"F32\\",\\"shape\\":[1000000,1000000],\\"data_offsets\\":[0,4]}}";
	ByteWriter badBig = ByteWriter();
	badBig.writeBytes(SafetensorsHeaderLen(u64(bigShapeJSON.length)).encode()); badBig.writeString(bigShapeJSON); badBig.writeU32LE(0);
	bool cStBig = false; try { SafetensorsCodec.decode(badBig.toMemoryRange()); } catch (FormatError e) { cStBig = true; }
	Map<string, Tensor> badMetaName = Map<string, Tensor>(); badMetaName["__metadata__"] = b;
	bool cReservedMeta = false; try { SafetensorsCodec.encode(badMetaName); } catch (InvalidArgumentError e) { cReservedMeta = true; }
	Console.print(cOv && cOob && cStDup && cStBig && cReservedMeta);

	// 2. GGUFCodec v3 round-trip (consistent (tensors, metadata, alignment) arg order + tensorF32 + shape)
	Map<string, string> gMeta = Map<string, string>();
	gMeta["general.architecture"] = "llama";
	gMeta["general.name"] = "tiny-test";
	MemoryRange<u8> gguf32 = GGUFCodec.encode(tensors, gMeta, 32);
	GGUFFile gf32 = GGUFCodec.decode(gguf32);
	MemoryRange<u8> gguf64 = GGUFCodec.encode(tensors, gMeta, 64);
	GGUFFile gf64 = GGUFCodec.decode(gguf64);
	bool cAlign0 = false; try { GGUFCodec.encode(tensors, gMeta, 0); } catch (InvalidArgumentError e) { cAlign0 = true; }
	bool cAlign48 = false; try { GGUFCodec.encode(tensors, gMeta, 48); } catch (InvalidArgumentError e) { cAlign48 = true; }
	bool metaArchOk = false;
	GGUFValue? archVal = gf32.metadataValue("general.architecture");
	if (archVal != null) {
		switch (archVal) {
			case GGUFValue.String(s): metaArchOk = s == "llama";
			default: metaArchOk = false;
		}
	}
	GGUFTensorInfo? gfWInfo = gf32.findTensor("weight");
	const MemoryRange<u8> rawW32 = gf32.tensorBytes("weight");
	const MemoryRange<u8> rawW64 = gf64.tensorBytes("weight");
	Tensor gfW = gf32.tensorF32("weight");
	Console.print(gf32.length == 2 && gf32.version == 3 && gf32.alignment == 32 && gf64.alignment == 64 && gf64.metadataKvCount == 3 && gf64.dataOffset % 64 == 0 && gfWInfo != null && gfWInfo.shape.length == 2 && gfW == w && rawW32 == rawW64 && rawW32.length == 24 && metaArchOk && cAlign0 && cAlign48);

	// 3. GGUF malformed rejections: bad magic, truncated, invalid general.alignment, dup name, unaligned & overlapping offsets
	MemoryRange<u8> badMagic = MemoryRange.allocate<u8>(gguf32.length);
	badMagic.copyFrom(gguf32); badMagic[0] = 0;
	bool cMagic = false; try { GGUFCodec.decode(badMagic); } catch (FormatError e) { cMagic = true; }
	bool cTrunc = false; try { GGUFCodec.decode(gguf32.subrange(0, gguf32.length - 4)); } catch (FormatError e) { cTrunc = true; }

	ByteWriter badAl = ByteWriter(); badAl.writeBytes(GGUFHeader(TEST_GGUF_MAGIC, 3, 0, 1).encode());
	badAl.writeU64LE(17); badAl.writeString("general.alignment"); badAl.writeU32LE(u32(GGUFValueType.UInt32)); badAl.writeU32LE(30);
	bool cBadAl = false; try { GGUFCodec.decode(badAl.toMemoryRange()); } catch (FormatError e) { cBadAl = true; }

	ByteWriter gDup = ByteWriter(); gDup.writeBytes(GGUFHeader(TEST_GGUF_MAGIC, 3, 2, 0).encode());
	for (i64 k = 0; k < 2; k += 1) { gDup.writeU64LE(1); gDup.writeString("t"); gDup.writeU32LE(1); gDup.writeU64LE(1); gDup.writeU32LE(0); gDup.writeU64LE(u64(k * 32)); }
	while (gDup.length < 128) { gDup.writeU8(0); }
	bool cGDup = false; try { GGUFCodec.decode(gDup.toMemoryRange()); } catch (FormatError e) { cGDup = true; }

	ByteWriter gUnal = ByteWriter(); gUnal.writeBytes(GGUFHeader(TEST_GGUF_MAGIC, 3, 1, 0).encode());
	gUnal.writeU64LE(1); gUnal.writeString("t"); gUnal.writeU32LE(1); gUnal.writeU64LE(1); gUnal.writeU32LE(0); gUnal.writeU64LE(4);
	while (gUnal.length < 128) { gUnal.writeU8(0); }
	bool cGUnal = false; try { GGUFCodec.decode(gUnal.toMemoryRange()); } catch (FormatError e) { cGUnal = true; }

	ByteWriter gOv = ByteWriter(); gOv.writeBytes(GGUFHeader(TEST_GGUF_MAGIC, 3, 2, 0).encode());
	gOv.writeU64LE(1); gOv.writeString("a"); gOv.writeU32LE(1); gOv.writeU64LE(2); gOv.writeU32LE(0); gOv.writeU64LE(0);
	gOv.writeU64LE(1); gOv.writeString("b"); gOv.writeU32LE(1); gOv.writeU64LE(2); gOv.writeU32LE(0); gOv.writeU64LE(0);
	while (gOv.length < 128) { gOv.writeU8(0); }
	bool cGOv = false; try { GGUFCodec.decode(gOv.toMemoryRange()); } catch (FormatError e) { cGOv = true; }
	Console.print(cMagic && cTrunc && cBadAl && cGDup && cGUnal && cGOv);
}
""")
        self.assertEqual(lines, ["true"] * 4)

    def test_ml_gpu_kernels_compile_across_targets(self):
        self._verify_gpu_kernel_file(
            ROOT / "stdlib" / "ML" / "Kernels.btrc",
            ("mlMatMul", "mlReLUCompute", "mlSaxpyCompute"),
        )


if __name__ == "__main__":
    unittest.main()
