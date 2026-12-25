"""全国真实电网分区、100m 风电/POA 光伏物理出力模型与 38 节点跨区联合调度引擎。"""

from .physics import (
    air_density_kg_m3,
    optimal_pv_tilt_deg,
    solar_cf_poa,
    solar_cf_poa_vec,
    wind_cf_100m,
    wind_cf_100m_vec,
)
from .forecast import (
    cached_grid_dispatch,
    grid_dispatch_forecast,
    grid_dispatch_loop,
)
from .topology import (
    GRID_CORRIDORS,
    GRID_NODES,
    GRID_REGION_ORDER,
    OFFICIAL_BENCHMARKS,
    assign_county_to_node,
    assign_station_to_node,
    grid_region_for_province,
)

__all__ = [
    "GRID_CORRIDORS",
    "GRID_NODES",
    "GRID_REGION_ORDER",
    "OFFICIAL_BENCHMARKS",
    "air_density_kg_m3",
    "assign_county_to_node",
    "assign_station_to_node",
    "cached_grid_dispatch",
    "grid_dispatch_forecast",
    "grid_dispatch_loop",
    "grid_region_for_province",
    "optimal_pv_tilt_deg",
    "solar_cf_poa",
    "solar_cf_poa_vec",
    "wind_cf_100m",
    "wind_cf_100m_vec",
]
