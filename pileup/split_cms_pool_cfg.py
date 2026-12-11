# cmsRun pileup/split_cms_pool_cfg.py <in.root> <out.root> <skip> <n> <LZMA|ZSTD>
# Copies events skip+1 .. skip+n of a GEN-SIM pool file, in the file's order, with every product kept (pileup/split_cms_pool.sh
# runs it once per output file). Nothing is simulated or recomputed: the events are read and written.
#   LZMA  the settings of the pool file's own production step (event content RAWSIM of cmsDriver.py: LZMA level 1,
#         a cluster of events is closed at 20 MB), ROOT compression setting 201
#   ZSTD  the output module's own defaults in CMSSW_14_0_21 (IOPool/Output/src/PoolOutputModule.cc: ZSTD level 4, 20 MB),
#         ROOT compression setting 504, written out here so that a later release cannot change them unnoticed
# fastCloning is off: with it, a copy of a WHOLE file takes the input's baskets as they are and keeps the input's compression,
# whatever is asked for here (seen: a 250-event "ZSTD" copy of a 250-event file came out as LZMA).
import sys
import FWCore.ParameterSet.Config as cms

inp, out, skip, n, comp = sys.argv[-5], sys.argv[-4], int(sys.argv[-3]), int(sys.argv[-2]), sys.argv[-1]
LEVEL = {"LZMA": 1, "ZSTD": 4}
if comp not in LEVEL: raise RuntimeError(f"compression '{comp}': LZMA or ZSTD")

process = cms.Process("SPLIT")
process.load("FWCore.MessageService.MessageLogger_cfi")
process.MessageLogger.cerr.FwkReport.reportEvery = 1000
process.source = cms.Source("PoolSource", fileNames = cms.untracked.vstring("file:" + inp), skipEvents = cms.untracked.uint32(skip))
process.maxEvents = cms.untracked.PSet(input = cms.untracked.int32(n))
process.out = cms.OutputModule("PoolOutputModule",
    fileName = cms.untracked.string("file:" + out),
    outputCommands = cms.untracked.vstring("keep *"),
    fastCloning = cms.untracked.bool(False),
    compressionAlgorithm = cms.untracked.string(comp),
    compressionLevel = cms.untracked.int32(LEVEL[comp]),
    eventAutoFlushCompressedSize = cms.untracked.int32(20 * 1024 * 1024))
process.e = cms.EndPath(process.out)
