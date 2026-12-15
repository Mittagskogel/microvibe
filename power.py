#!/usr/bin/env python3
"""Energy model for the Microwave Farm.

Converts measured token throughput into GPU-equivalent load and watts:

  decode  tok/s/GPU = 8 * mem_bw_gbs * mfu_mem / (active_b * bits_per_weight)
  prefill tok/s/GPU = peak_flops * mfu_compute / (2 * params)
  a cache-read token costs cache_discount * a decoded token

  GPU-equivalent utilization  u = GPU-seconds consumed / wall-clock seconds
  reserved power = ceil(u) * gpu_tdp   (discrete; drives the microwaves)
  marginal power = u * gpu_tdp         (true marginal draw)

All hardware numbers are placeholders in models.yaml until real data lands.
"""
import os
import math

import yaml

HERE = os.path.dirname(os.path.abspath(__file__))


class PowerModel:
    def __init__(self, path=None):
        path = path or os.path.join(HERE, "models.yaml")
        with open(path) as f:
            self.cfg = yaml.safe_load(f)
        self._rates = {}

    def rates(self, model):
        """Return (decode_tok_s_per_gpu, prefill_tok_s_per_gpu, provider_cfg)."""
        if model in self._rates:
            return self._rates[model]
        defaults = self.cfg.get("defaults", {})
        m = self.cfg.get("models", {}).get(model, {})
        prov_name = m.get("provider") or defaults.get("provider") or "swissai"
        prov = self.cfg["providers"].get(prov_name) or next(iter(self.cfg["providers"].values()))
        params_b = m.get("params_b") or defaults.get("params_b", 200)
        active_b = m.get("active_b") or defaults.get("active_b", 25)
        bits = m.get("bits_per_weight", defaults.get("bits_per_weight", 1))

        t_dec = 8.0 * float(prov["gpu_mem_bw_gbs"]) * float(prov["mfu_mem"]) / (active_b * bits)
        t_pre = float(prov["gpu_peak_flops"]) * float(prov["mfu_compute"]) / (2.0 * params_b * 1e9)
        out = (t_dec, t_pre, prov)
        self._rates[model] = out
        return out

    def gpu_seconds(self, model, d_out, d_rt, d_in, d_cr):
        """GPU-seconds consumed by a batch of token deltas."""
        t_dec, t_pre, _ = self.rates(model)
        disc = self.cfg.get("cache_discount", 0.15)
        gpu_s = d_out / t_dec + d_rt / t_dec + d_in / t_pre + (d_cr * disc) / t_dec
        return max(0.0, gpu_s)

    def provider_spec(self, model):
        """(gpu_tdp_w, pue, label) for a model's provider."""
        _, _, prov = self.rates(model)
        return (float(prov["gpu_tdp_w"]), float(prov.get("pue", 1.0)),
                prov.get("label", "?"))
