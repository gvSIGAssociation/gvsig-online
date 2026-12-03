<sld:StyledLayerDescriptor xmlns:sld="http://www.opengis.net/sld" xmlns:ogc="http://www.opengis.net/ogc" xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" version="1.0.0">
  <sld:NamedLayer>
    <sld:Name>test_layer</sld:Name>
    <sld:UserStyle>
      <sld:Name>cp</sld:Name>
      <sld:Title>cp title</sld:Title>
      <sld:FeatureTypeStyle>
                        <sld:Transformation>
                            <ogc:Function name="gs:PointStacker">
                                <ogc:Function name="parameter">
                                    <ogc:Literal>data</ogc:Literal>
                                </ogc:Function>
                                <ogc:Function name="parameter">
                                    <ogc:Literal>cellSize</ogc:Literal>
                                    <ogc:Literal>30</ogc:Literal>
                                </ogc:Function>
                                <ogc:Function name="parameter">
                                    <ogc:Literal>outputBBOX</ogc:Literal>
                                    <ogc:Function name="env">
                                        <ogc:Literal>wms_bbox</ogc:Literal>
                                    </ogc:Function>
                                </ogc:Function>
                                <ogc:Function name="parameter">
                                    <ogc:Literal>outputWidth</ogc:Literal>
                                    <ogc:Function name="env">
                                        <ogc:Literal>wms_width</ogc:Literal>
                                    </ogc:Function>
                                </ogc:Function>
                                <ogc:Function name="parameter">
                                    <ogc:Literal>outputHeight</ogc:Literal>
                                    <ogc:Function name="env">
                                       <ogc:Literal>wms_height</ogc:Literal>
                                    </ogc:Function>
                                </ogc:Function>
                                <ogc:Function name="parameter">
                                    <ogc:Literal>preserveLocation</ogc:Literal>
                                    <ogc:Literal>Superimposed</ogc:Literal>
                                </ogc:Function>
                            </ogc:Function>
                       </sld:Transformation>
        <sld:Rule>
          <sld:Name>cp_single</sld:Name>
          <sld:Title>cp_single</sld:Title>
          <ogc:Filter>
            <ogc:PropertyIsEqualTo>
              <ogc:PropertyName>count</ogc:PropertyName>
              <ogc:Literal>1</ogc:Literal>
            </ogc:PropertyIsEqualTo>
          </ogc:Filter>
          <sld:PointSymbolizer>
            <sld:Graphic>
              <sld:Mark>
                <sld:WellKnownName>circle</sld:WellKnownName>
                <sld:Fill>
                  <sld:CssParameter name="fill">#00ff00</sld:CssParameter>
                  <sld:CssParameter name="fill-opacity">1.0</sld:CssParameter>
                </sld:Fill>
                <sld:Stroke>
                  <sld:CssParameter name="stroke">#000000</sld:CssParameter>
                  <sld:CssParameter name="stroke-width">1</sld:CssParameter>
                  <sld:CssParameter name="stroke-opacity">1.0</sld:CssParameter>
                </sld:Stroke>
              </sld:Mark>
              <sld:Opacity>1</sld:Opacity>
              <sld:Size>10</sld:Size>
              <sld:Rotation>0</sld:Rotation>
            </sld:Graphic>
          </sld:PointSymbolizer>
        </sld:Rule>
        <sld:Rule>
          <sld:Name>cp_cluster</sld:Name>
          <sld:Title>cp_cluster</sld:Title>
          <ogc:Filter>
            <ogc:PropertyIsGreaterThan>
              <ogc:PropertyName>count</ogc:PropertyName>
              <ogc:Literal>1</ogc:Literal>
            </ogc:PropertyIsGreaterThan>
          </ogc:Filter>
          <sld:PointSymbolizer>
            <sld:Graphic>
              <sld:Mark>
                <sld:WellKnownName>circle</sld:WellKnownName>
                <sld:Fill>
                  <sld:CssParameter name="fill">#00ff00</sld:CssParameter>
                  <sld:CssParameter name="fill-opacity">1.0</sld:CssParameter>
                </sld:Fill>
                <sld:Stroke>
                  <sld:CssParameter name="stroke">#000000</sld:CssParameter>
                  <sld:CssParameter name="stroke-width">1</sld:CssParameter>
                  <sld:CssParameter name="stroke-opacity">1.0</sld:CssParameter>
                </sld:Stroke>
              </sld:Mark>
              <sld:Opacity>1</sld:Opacity>
              <sld:Size>10</sld:Size>
              <sld:Rotation>0</sld:Rotation>
            </sld:Graphic>
          </sld:PointSymbolizer>
        </sld:Rule>
      </sld:FeatureTypeStyle>
    </sld:UserStyle>
  </sld:NamedLayer>
</sld:StyledLayerDescriptor>
