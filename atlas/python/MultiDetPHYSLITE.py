"""Derivation_tf.py postInclude: add constituent-level content to the DAOD_PHYSLITE output stream, so one ATLAS file
carries analysis objects (PHYSLITE) plus particle-flow objects before overlap removal, the full truth record and,
optionally, tracks and topoclusters. Everything is written the derivation way (dynamic aux branches), so uproot reads it.

    Derivation_tf.py --CA --formats PHYSLITE --postInclude "default:MultiDetPHYSLITE.AddMultiDetContent" ...

Branch naming in the output: the added containers keep their native aux store, split into per-variable branches
    <Container>Aux./<Container>Aux.<variable>      e.g. TruthParticlesAux./TruthParticlesAux.pdgId
(uproot reads these directly), while PHYSLITE's own slimmed containers use <Container>AuxDyn.<variable>.
When "tracks" is requested, PHYSLITE's InDetTrackParticles thinning tools are removed from the kernel so that every
reconstructed track is kept (PHYSLITE alone keeps only tracks attached to analysis objects).

Content groups (env ATLAS_EXTRA_CONTENT, default "pflow jetinputs cssk jetlinks elelh truth tracks clusters"):
  pflow    GlobalCharged/NeutralParticleFlowObjects     (the flow elements ATLAS clusters into AntiKt4EMPFlowJets: the JetETMiss
                                                        list minus charged objects linked to LHMedium electrons / Medium muons)
  pflowraw JetETMissCharged/NeutralParticleFlowObjects  (the list before that lepton removal)
  jetinputs CHSGCharged/NeutralParticleFlowObjects      (the Global list as the jet finder sees it: shallow copies after CorrectPFO
                                                        (charged pt x WeightPFOTool weight, neutral origin correction) and CHS
                                                        (matchedToPV); same order as the Global containers, so weight = pt ratio)
  cssk     CSSKGNeutralParticleFlowObjects              (the neutrals as ATLAS's CS+SK jet inputs see them: the derivation runs the
                                                        GPFlowCSSK sequence CorrectPFO, ConstituentSubtractor, SoftKiller, CHS for
                                                        its large-R UFO jets; shallow copies, same order as GlobalNeutral, objects
                                                        removed by the subtraction have pt 0)
  jetlinks constituentLinks / constituentWeights on AnalysisJets (which jet inputs each PHYSLITE jet was clustered from;
                                                        summing the linked CHSG objects reproduces JetConstitScaleMomentum exactly)
  elelh    DFCommonElectronsLH{Loose,Medium,Tight}Result on AnalysisElectrons (the continuous likelihood discriminant behind
                                                        the working-point flags, so other experiments' scores can be matched to it)
  truth    TruthParticles, TruthVertices                (full generator record as stored by ATLAS)
  tracks   InDetTrackParticles                          (perigee parameters, fit quality, hit counts, truth link)
  clusters CaloCalTopoClusters                          (calibrated and raw 4-vectors, moments)
"""
import os
from AthenaCommon.Logging import logging
log = logging.getLogger("MultiDetPHYSLITE")

CONTENT = {
    "pflow": [
        "xAOD::FlowElementContainer#GlobalChargedParticleFlowObjects",
        "xAOD::FlowElementAuxContainer#GlobalChargedParticleFlowObjectsAux.",
        "xAOD::FlowElementContainer#GlobalNeutralParticleFlowObjects",
        "xAOD::FlowElementAuxContainer#GlobalNeutralParticleFlowObjectsAux.",
    ],
    "jetinputs": [
        "xAOD::FlowElementContainer#CHSGChargedParticleFlowObjects",
        "xAOD::ShallowAuxContainer#CHSGChargedParticleFlowObjectsAux.",
        "xAOD::FlowElementContainer#CHSGNeutralParticleFlowObjects",
        "xAOD::ShallowAuxContainer#CHSGNeutralParticleFlowObjectsAux.",
    ],
    "cssk": [
        "xAOD::FlowElementContainer#CSSKGNeutralParticleFlowObjects",
        "xAOD::ShallowAuxContainer#CSSKGNeutralParticleFlowObjectsAux.",
    ],
    "jetlinks": [],   # no new container: variables appended to the PHYSLITE AnalysisJets item, see AddMultiDetContent
    "elelh": [],      # no new container: the likelihood wrappers are told to store their discriminant, see AddMultiDetContent
    "pflowraw": [
        "xAOD::FlowElementContainer#JetETMissChargedParticleFlowObjects",
        "xAOD::FlowElementAuxContainer#JetETMissChargedParticleFlowObjectsAux.",
        "xAOD::FlowElementContainer#JetETMissNeutralParticleFlowObjects",
        "xAOD::FlowElementAuxContainer#JetETMissNeutralParticleFlowObjectsAux.",
    ],
    "truth": [
        "xAOD::TruthParticleContainer#TruthParticles",
        "xAOD::TruthParticleAuxContainer#TruthParticlesAux.",
        "xAOD::TruthVertexContainer#TruthVertices",
        "xAOD::TruthVertexAuxContainer#TruthVerticesAux.",
    ],
    "tracks": [
        "xAOD::TrackParticleContainer#InDetTrackParticles",
        "xAOD::TrackParticleAuxContainer#InDetTrackParticlesAux.d0.z0.phi.theta.qOverP.vz.chiSquared.numberDoF"
        ".numberOfInnermostPixelLayerHits.numberOfPixelHits.numberOfSCTHits.numberOfTRTHits.numberOfPixelHoles.numberOfSCTHoles"
        ".truthParticleLink.truthMatchProbability.truthType.truthOrigin",
    ],
    "clusters": [
        "xAOD::CaloClusterContainer#CaloCalTopoClusters",
        "xAOD::CaloClusterAuxContainer#CaloCalTopoClustersAux.calE.calEta.calPhi.calM.rawE.rawEta.rawPhi.rawM.time.clusterSize"
        ".CENTER_LAMBDA.SECOND_R.SECOND_LAMBDA.EM_PROBABILITY.ENG_FRAC_EM.ISOLATION",
    ],
}

def AddMultiDetContent(flags, cfg):
    groups = os.environ.get("ATLAS_EXTRA_CONTENT", "pflow jetinputs cssk jetlinks elelh truth tracks clusters").split()
    if "cssk" in groups and not any("GPFlowCSSK" in a.getName() for a in cfg.getEventAlgos()):
        log.warning("MultiDetPHYSLITE: this derivation does not run the GPFlowCSSK constituent sequence; 'cssk' group skipped")
        groups.remove("cssk")
    items = [i for g in groups for i in CONTENT[g]]
    stream = None
    for alg in cfg.getEventAlgos():
        if alg.getType() == "AthenaOutputStream" and "PHYSLITE" in alg.getName():
            stream = alg; break
    if stream is None:
        names = [f"{a.getName()}({a.getType()})" for a in cfg.getEventAlgos() if a.getType() == "AthenaOutputStream"]
        raise RuntimeError(f"MultiDetPHYSLITE: PHYSLITE output stream not found; output streams present: {names}")
    new = [i for i in items if i not in stream.ItemList]
    stream.ItemList += new
    if "jetlinks" in groups:
        JETVARS = ".constituentLinks.constituentWeights"
        stream.ItemList = [i + JETVARS if "#AnalysisJetsAux." in i and "constituentLinks" not in i else i for i in stream.ItemList]
        log.info("MultiDetPHYSLITE: AnalysisJets items: %s", [i[:60] for i in stream.ItemList if "#AnalysisJets" in i])
    log.info("MultiDetPHYSLITE: added %d items (%s) to %s", len(new), " ".join(groups), stream.getName())
    if "elelh" in groups:
        # DerivationFramework::EGElectronLikelihoodToolWrapper decorates <name> (pass) and <name>IsEMValue; with a
        # decoratorResult key it also stores the discriminant. PHYSLITE configures the wrappers with StoreTResult=False.
        WRAPPERS = {"ElectronPassLHLoose": "DFCommonElectronsLHLoose", "ElectronPassLHMedium": "DFCommonElectronsLHMedium", "ElectronPassLHTight": "DFCommonElectronsLHTight"}
        done = []
        for alg in cfg.getEventAlgos():
            for tool in getattr(alg, "AugmentationTools", []):
                if isinstance(tool, str): continue            # 24.0: some handle arrays hold tool names, not configurables
                if tool.getName() in WRAPPERS:
                    tool.StoreTResult = True; tool.decoratorResult = WRAPPERS[tool.getName()] + "Result"; done.append(WRAPPERS[tool.getName()] + "Result")
        stream.ItemList = [i + "".join("." + d for d in done) if "#AnalysisElectronsAux." in i and done and done[0] not in i else i for i in stream.ItemList]
        log.info("MultiDetPHYSLITE: electron likelihood discriminants stored: %s", done)
    if "tracks" in groups:
        # PHYSLITE thins InDetTrackParticles with several tools (tracks of electrons, muons, taus, di-taus, generic
        # object-associated tracks); a track survives if ANY tool keeps it, so all of them must go to keep every track.
        # egamma calo-cluster thinning (egammaClusters) is unrelated and stays.
        TRACK_THINNERS = ("TrackParticleThinning", "TPThinning", "TauJetThinning", "TauJets_MuonRMThinning", "DiTau", "MuonTP")
        removed = []
        for alg in cfg.getEventAlgos():
            if alg.getName() != "PHYSLITEKernel": continue
            keep = []
            tname = lambda t: t if isinstance(t, str) else t.getName()
            for tool in alg.ThinningTools:
                if any(k in tname(tool) for k in TRACK_THINNERS): removed.append(tname(tool))
                else: keep.append(tool)
            alg.ThinningTools = keep
            log.info("MultiDetPHYSLITE: thinning tools kept: %s", [tname(t) for t in keep])
        log.info("MultiDetPHYSLITE: removed track thinning tools so all InDetTrackParticles are kept: %s", removed)
