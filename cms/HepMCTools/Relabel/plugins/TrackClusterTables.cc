// NanoAOD flat tables for RECO-level tracks and particle-flow clusters (see python/pfnano_customise.py).
//
//   SimpleRecoPFClusterFlatTableProducer : SimpleFlatTableProducer<reco::PFCluster>. CMSSW_14_0_25 instantiates the
//       template for reco::Track (SimpleTrackFlatTableProducer, PhysicsTools/NanoAOD) but not for reco::PFCluster.
//   TrackPVImpactParameterProducer : ValueMap<float> "dxy" and "dz" of every track with respect to the leading
//       primary vertex. The string-expression table producer only sees the track itself, so anything that needs a
//       second event product has to come in as an external variable.
#include "PhysicsTools/NanoAOD/interface/SimpleFlatTableProducer.h"
#include "DataFormats/ParticleFlowReco/interface/PFCluster.h"
typedef SimpleFlatTableProducer<reco::PFCluster> SimpleRecoPFClusterFlatTableProducer;

#include "FWCore/Framework/interface/global/EDProducer.h"
#include "FWCore/Framework/interface/Event.h"
#include "FWCore/ParameterSet/interface/ParameterSet.h"
#include "FWCore/ParameterSet/interface/ConfigurationDescriptions.h"
#include "FWCore/ParameterSet/interface/ParameterSetDescription.h"
#include "DataFormats/Common/interface/ValueMap.h"
#include "DataFormats/TrackReco/interface/Track.h"
#include "DataFormats/TrackReco/interface/TrackFwd.h"
#include "DataFormats/VertexReco/interface/Vertex.h"
#include "DataFormats/VertexReco/interface/VertexFwd.h"

class TrackPVImpactParameterProducer : public edm::global::EDProducer<> {
public:
  explicit TrackPVImpactParameterProducer(const edm::ParameterSet& ps)
      : tracksToken_(consumes<reco::TrackCollection>(ps.getParameter<edm::InputTag>("src"))),
        verticesToken_(consumes<reco::VertexCollection>(ps.getParameter<edm::InputTag>("vertices"))) {
    produces<edm::ValueMap<float>>("dxy");
    produces<edm::ValueMap<float>>("dz");
  }
  void produce(edm::StreamID, edm::Event& e, const edm::EventSetup&) const override {
    const auto& tracks = e.getHandle(tracksToken_);
    const auto& vertices = e.get(verticesToken_);
    // offlineSlimmedPrimaryVertices is never empty in practice (a beamspot-based fake vertex is stored when the
    // fit finds none); the detector origin is only a guard against an empty collection.
    const reco::TrackBase::Point pv = vertices.empty() ? reco::TrackBase::Point(0, 0, 0) : vertices.front().position();
    std::vector<float> dxy, dz;
    dxy.reserve(tracks->size());
    dz.reserve(tracks->size());
    for (const auto& t : *tracks) {
      dxy.push_back(t.dxy(pv));
      dz.push_back(t.dz(pv));
    }
    put(e, tracks, dxy, "dxy");
    put(e, tracks, dz, "dz");
  }
  static void fillDescriptions(edm::ConfigurationDescriptions& d) {
    edm::ParameterSetDescription desc;
    desc.add<edm::InputTag>("src", edm::InputTag("generalTracks"));
    desc.add<edm::InputTag>("vertices", edm::InputTag("offlineSlimmedPrimaryVertices"));
    d.addWithDefaultLabel(desc);
  }

private:
  static void put(edm::Event& e,
                  const edm::Handle<reco::TrackCollection>& tracks,
                  const std::vector<float>& values,
                  const std::string& name) {
    auto out = std::make_unique<edm::ValueMap<float>>();
    edm::ValueMap<float>::Filler filler(*out);
    filler.insert(tracks, values.begin(), values.end());
    filler.fill();
    e.put(std::move(out), name);
  }
  const edm::EDGetTokenT<reco::TrackCollection> tracksToken_;
  const edm::EDGetTokenT<reco::VertexCollection> verticesToken_;
};

#include "FWCore/Framework/interface/MakerMacros.h"
DEFINE_FWK_MODULE(SimpleRecoPFClusterFlatTableProducer);
DEFINE_FWK_MODULE(TrackPVImpactParameterProducer);
