import FWCore.ParameterSet.Config as cms

def allPF(process):
    """NanoAOD + ALL packed PF candidates (not only jet constituents), via the in-release PFNano (custom_btv_cff).
    Adds PFCands_* (pt, eta, phi, mass, pdgId, charge, puppiWeight, ...) for every packedPFCandidate, the
    jet<->candidate index tables (JetPFCands_*, FatJetPFCands_*) and the gen-level GenCands_* for all packedGenParticles."""
    from PhysicsTools.NanoAOD.custom_btv_cff import btvNano_switch, BTVCustomNanoAOD
    btvNano_switch.btvNano_addallPF_switch = True
    return BTVCustomNanoAOD(process)


# ---- RECO-level tracks and particle-flow clusters (CMS_TRACKS_CLUSTERS=1 in cms/run_cms.sh) ----
# The two functions below belong together: keepTracksClusters makes the RECO collections survive into MiniAOD
# (step 3), tracksClusters turns them into flat NanoAOD tables (step 4). The NANO step fails with ProductNotFound
# if the tables are requested on a MiniAOD file that was written without the keep statements.
PFCLUSTER_SOURCES = (("ECAL", "particleFlowClusterECAL"), ("HCAL", "particleFlowClusterHCAL"), ("HF", "particleFlowClusterHF"))

def keepTracksClusters(process):
    """RECO,PAT step: keep generalTracks (reco::Track only: no TrackExtra, no hits) and the ECAL/HCAL/HF PF clusters
    in the MiniAOD output."""
    keep = ["keep recoTracks_generalTracks_*_*"] + ["keep recoPFClusters_%s_*_*" % src for _, src in PFCLUSTER_SOURCES]
    process.MINIAODSIMoutput.outputCommands.extend(keep)
    return process

def tracksClusters(process):
    """NANO step: Track_* (every reco::Track of generalTracks) and PFCluster{ECAL,HCAL,HF}_* (every reco::PFCluster of
    particleFlowCluster{ECAL,HCAL,HF}). Needs a MiniAOD file written with keepTracksClusters."""
    from PhysicsTools.NanoAOD.common_cff import Var, ExtVar
    process.trackClusterTablesTask = cms.Task()
    process.schedule.associate(process.trackClusterTablesTask)

    # dxy/dz with respect to the leading primary vertex need a second event product, which the string-expression
    # table producer cannot reach: computed by a small producer (plugins/TrackClusterTables.cc) and attached as
    # external variables.
    process.generalTrackPVImpact = cms.EDProducer("TrackPVImpactParameterProducer",
        src = cms.InputTag("generalTracks"),
        vertices = cms.InputTag("offlineSlimmedPrimaryVertices"))
    process.generalTrackTable = cms.EDProducer("SimpleTrackFlatTableProducer",   # in-release instantiation for reco::Track
        src = cms.InputTag("generalTracks"),
        cut = cms.string(""),
        name = cms.string("Track"),
        doc = cms.string("all reco::Tracks of generalTracks (no selection)"),
        variables = cms.PSet(
            pt = Var("pt", float, precision=-1, doc="transverse momentum [GeV]"),
            eta = Var("eta", float, precision=12, doc="pseudorapidity of the momentum at the point of closest approach to the beam line"),
            phi = Var("phi", float, precision=12, doc="azimuth of the momentum at the point of closest approach to the beam line"),
            charge = Var("charge", "int16", doc="electric charge"),
            chi2 = Var("chi2", float, precision=10, doc="chi2 of the track fit"),
            ndof = Var("ndof", float, precision=10, doc="number of degrees of freedom of the track fit"),
            nValidHits = Var("numberOfValidHits", "uint8", doc="number of valid hits (pixel + strip)"),
            nPixelHits = Var("hitPattern().numberOfValidPixelHits()", "uint8", doc="number of valid pixel hits"),
            highPurity = Var("quality('highPurity')", bool, doc="track passes the highPurity quality selection"),
            qualityMask = Var("qualityMask", "uint8", doc="reco::TrackBase::TrackQuality bit mask: 1 loose, 2 tight, 4 highPurity, 8 confirmed, 16 goodIterative, 32 looseSetWithPV, 64 highPuritySetWithPV, 128 discarded"),
        ),
        externalVariables = cms.PSet(
            dxy = ExtVar(cms.InputTag("generalTrackPVImpact", "dxy"), float, precision=10, doc="transverse impact parameter with respect to the leading primary vertex (offlineSlimmedPrimaryVertices[0]) [cm]"),
            dz = ExtVar(cms.InputTag("generalTrackPVImpact", "dz"), float, precision=10, doc="longitudinal impact parameter with respect to the leading primary vertex (offlineSlimmedPrimaryVertices[0]) [cm]"),
        ))
    process.trackClusterTablesTask.add(process.generalTrackPVImpact, process.generalTrackTable)

    for det, src in PFCLUSTER_SOURCES:
        table = cms.EDProducer("SimpleRecoPFClusterFlatTableProducer",   # instantiated in plugins/TrackClusterTables.cc
            src = cms.InputTag(src),
            cut = cms.string(""),
            name = cms.string("PFCluster" + det),
            doc = cms.string("all reco::PFClusters of %s (no selection)" % src),
            variables = cms.PSet(
                energy = Var("energy", float, precision=-1, doc="cluster energy [GeV]"),
                correctedEnergy = Var("correctedEnergy", float, precision=-1, doc="corrected cluster energy [GeV]; -1 if the producer applies no correction"),
                eta = Var("eta", float, precision=12, doc="pseudorapidity of the cluster position seen from the detector origin"),
                phi = Var("phi", float, precision=12, doc="azimuth of the cluster position"),
                layer = Var("layer", "int16", doc="PFLayer::Layer: -12 PS2, -11 PS1, -2 ECAL endcap, -1 ECAL barrel, 1 HCAL barrel, 2 HO, 3 HCAL endcap, 11 HF EM, 12 HF HAD"),
                time = Var("time", float, precision=10, doc="cluster time [ns]"),
                size = Var("recHitFractions().size()", "uint16", doc="number of rec-hit fractions in the cluster"),
            ))
        setattr(process, "pfCluster%sTable" % det, table)
        process.trackClusterTablesTask.add(table)
    return process
